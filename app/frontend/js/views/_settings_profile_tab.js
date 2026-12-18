/**
 * Koinohrista v2 — Settings Tab 1: Profile & Accessibility, Password, 2FA TOTP & Masked IBANs.
 * Pure Vanilla ES6+, XSS-safe SVG QR parsing (`DOMParser`), zero hardcoded UI strings.
 */

import {
  ApiError,
  changeSettingsPassword,
  confirmTotp,
  disableTotp,
  patchSettingsProfile,
  setupTotp,
  updateBuilding,
  withButtonLock,
} from "../core/api.js";
import { t } from "../core/i18n.js";
import {
  bindCopyHelper,
  closeDialog,
  createEl,
  openDialog,
  setChildren,
  setupDialog,
  showToast,
} from "../core/ui_primitives.js";

const CURRENCIES = ["EUR", "USD", "GBP", "CHF", "BGN", "RON", "ALL", "RSD", "PLN", "SEK"];
const COUNTRIES = ["GR", "CY", "DE", "FR", "ES", "IT", "GB", "US", "CH", "BG", "RO"];
const MESSAGING = ["email", "sms", "viber", "whatsapp", "telegram"];
const THEMES = ["light", "dark", "high_contrast"];
const ACCENTS = ["warm", "calm", "custom"];
const SCALES = ["100", "120", "140"];
const HEX_RE = /^#[0-9A-Fa-f]{6}$/;

const errMessage = (err) => (err instanceof ApiError && err.userMessage ? err.userMessage : t("errors.unknown_error"));
const alertBox = () => createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
const fieldWrap = (id, key, el) => createEl("div", { className: "field" }, [createEl("label", { for: id, text: t(key) }), el]);
const showErr = (el, msg) => {
  el.textContent = msg;
  el.hidden = false;
};

function makeSelect(id, options, selected, disabled = false) {
  return createEl(
    "select",
    { id, disabled },
    options.map(([value, label]) => createEl("option", { value, selected: String(value) === String(selected), text: label })),
  );
}

function sanitizeQrSvgNode(svgMarkup, doc = globalThis.document) {
  if (!svgMarkup || typeof globalThis.DOMParser !== "function" || !doc) return null;
  try {
    const parsed = new globalThis.DOMParser().parseFromString(String(svgMarkup), "image/svg+xml");
    const root = parsed?.documentElement;
    if (!root || root.tagName.toLowerCase() !== "svg") return null;
    const stack = [root];
    while (stack.length > 0) {
      const node = stack.pop();
      if (!node || node.nodeType !== 1) continue;
      for (const attr of Array.from(node.attributes || [])) {
        const n = attr.name.toLowerCase();
        const v = String(attr.value || "").trim().toLowerCase();
        if (n.startsWith("on") || ((n === "href" || n === "xlink:href") && v.startsWith("javascript:"))) {
          node.removeAttribute(attr.name);
        }
      }
      for (const child of Array.from(node.children || [])) {
        const tag = child.tagName.toLowerCase();
        if (tag === "script" || tag === "foreignobject") child.remove();
        else stack.push(child);
      }
    }
    const imported = doc.importNode(root, true);
    imported.classList.add("totp-qr-svg");
    imported.setAttribute("role", "img");
    imported.setAttribute("aria-label", t("settings.totp_qr_alt"));
    return imported;
  } catch {
    return null;
  }
}

function buildProfileCard({ ctx, store, isReadOnly, onRefresh }) {
  const p = ctx?.profile || {};
  const acc = ctx?.accessibility || {};
  const errEl = alertBox();
  const emailIn = createEl("input", { type: "email", id: "set-email", value: p.email || "", readonly: true, disabled: true });
  const phoneIn = createEl("input", {
    type: "tel",
    id: "set-phone",
    maxlength: "32",
    disabled: isReadOnly,
    value: p.phone_e164 || "",
    placeholder: t("settings.profile_phone_placeholder"),
  });
  const langSel = makeSelect("set-lang", [["el", "Ελληνικά (el)"], ["en", "English (en)"]], p.ui_language || "el", isReadOnly);
  const currSel = makeSelect("set-curr", CURRENCIES.map((c) => [c, c]), p.reporting_currency || "EUR", isReadOnly);
  const locSel = makeSelect("set-loc-c", COUNTRIES.map((c) => [c, c]), p.locale_country_code || "GR", isReadOnly);
  const taxSel = makeSelect("set-tax-c", COUNTRIES.map((c) => [c, c]), p.tax_residence_country || "GR", isReadOnly);
  const msgSel = makeSelect("set-msg", MESSAGING.map((m) => [m, t(`settings.messaging_${m}`)]), p.preferred_messaging || "email", isReadOnly);
  const themeSel = makeSelect("set-theme", THEMES.map((v) => [v, t(`accessibility.theme_${v}`)]), acc.theme_mode || "light", isReadOnly);
  const scaleSel = makeSelect("set-scale", SCALES.map((s) => [s, t(`accessibility.font_${s}`)]), String(acc.font_scale_pct || 100), isReadOnly);
  const accentSel = makeSelect("set-accent", ACCENTS.map((a) => [a, t(`accessibility.accent_${a}`)]), acc.accent_preset || "warm", isReadOnly);

  const initHex = HEX_RE.test(String(acc.accent_custom_hex || "")) ? String(acc.accent_custom_hex) : "#C2410C";
  const hexIn = createEl("input", { type: "text", id: "set-hex", maxlength: "7", disabled: isReadOnly, value: initHex, placeholder: t("accessibility.custom_hex_placeholder") });
  const pickerIn = createEl("input", { type: "color", id: "set-picker", disabled: isReadOnly, value: initHex, "aria-label": t("accessibility.color_picker_aria") });
  const customWrap = fieldWrap("set-hex", "accessibility.accent_custom_hex", createEl("div", { className: "cluster" }, [pickerIn, hexIn]));
  const hcHint = createEl("p", { className: "text-xs text-secondary", text: t("accessibility.high_contrast_accent_locked"), hidden: true });

  const syncAccentUi = () => {
    const isHc = themeSel.value === "high_contrast";
    const showCustom = !isHc && accentSel.value === "custom";
    accentSel.disabled = isReadOnly || isHc;
    hcHint.hidden = !isHc;
    customWrap.hidden = !showCustom;
    hexIn.disabled = isReadOnly || !showCustom;
    pickerIn.disabled = isReadOnly || !showCustom;
  };
  syncAccentUi();
  themeSel.addEventListener("change", syncAccentUi);
  accentSel.addEventListener("change", syncAccentUi);
  pickerIn.addEventListener("input", () => {
    hexIn.value = pickerIn.value.toUpperCase();
  });
  hexIn.addEventListener("input", () => {
    if (HEX_RE.test(hexIn.value.trim())) pickerIn.value = hexIn.value.trim();
  });

  const saveBtn = createEl("button", { type: "submit", className: "btn btn-primary", disabled: isReadOnly, text: t("actions.save") });
  const form = createEl("form", { className: "stack", novalidate: true }, [
    errEl,
    createEl("div", { className: "form-grid-2" }, [
      fieldWrap("set-email", "onboarding.email_label", emailIn),
      fieldWrap("set-phone", "settings.profile_phone", phoneIn),
      fieldWrap("set-lang", "settings.profile_locale", langSel),
      fieldWrap("set-curr", "settings.profile_currency", currSel),
      fieldWrap("set-loc-c", "settings.profile_locale_country", locSel),
      fieldWrap("set-tax-c", "settings.profile_tax_country", taxSel),
      fieldWrap("set-msg", "settings.profile_messaging", msgSel),
      fieldWrap("set-theme", "accessibility.theme_label", themeSel),
      fieldWrap("set-scale", "accessibility.font_scale_label", scaleSel),
      fieldWrap("set-accent", "accessibility.accent_label", accentSel),
    ]),
    hcHint,
    customWrap,
    createEl("div", { className: "cluster" }, [saveBtn]),
  ]);

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (isReadOnly) return;
    errEl.hidden = true;
    const rawPhone = phoneIn.value.trim();
    const isHc = themeSel.value === "high_contrast";
    const hexVal = hexIn.value.trim().toUpperCase();
    const payload = {
      phone_e164: rawPhone || null,
      clear_phone: !rawPhone && Boolean(p.phone_e164),
      ui_language: langSel.value,
      reporting_currency: currSel.value,
      locale_country_code: locSel.value,
      tax_residence_country: taxSel.value,
      preferred_messaging: msgSel.value,
      theme_mode: themeSel.value,
      font_scale_pct: Number(scaleSel.value),
      accent_preset: isHc ? acc.accent_preset || "warm" : accentSel.value,
      accent_custom_hex: !isHc && accentSel.value === "custom" ? (HEX_RE.test(hexVal) ? hexVal : pickerIn.value) : null,
    };
    await withButtonLock(saveBtn, async () => {
      try {
        const res = await patchSettingsProfile(payload);
        store?.setAccessibility?.(
          { theme_mode: res.theme_mode, accent_preset: res.accent_preset, accent_custom_hex: res.accent_custom_hex, font_scale_pct: res.font_scale_pct, ui_language: res.ui_language },
          { persistCache: true, syncLocale: true },
        );
        showToast(t("settings.profile_saved"), { variant: "success" });
        await onRefresh?.();
      } catch (err) {
        showErr(errEl, errMessage(err));
      }
    });
  });

  return createEl("section", { className: "card stack", "data-guide-id": "settings-profile-card" }, [
    createEl("h2", { className: "section-title", text: t("settings.profile_title") }),
    form,
  ]);
}

function buildPasswordCard({ isReadOnly }) {
  const errEl = alertBox();
  const curIn = createEl("input", { type: "password", id: "set-pwd-cur", maxlength: "256", disabled: isReadOnly, autocomplete: "current-password" });
  const newIn = createEl("input", { type: "password", id: "set-pwd-new", minlength: "8", maxlength: "256", disabled: isReadOnly, autocomplete: "new-password" });
  const confIn = createEl("input", { type: "password", id: "set-pwd-conf", minlength: "8", maxlength: "256", disabled: isReadOnly, autocomplete: "new-password" });
  const revokeCb = createEl("input", { type: "checkbox", id: "set-pwd-revoke", checked: true, disabled: isReadOnly });
  const submitBtn = createEl("button", { type: "submit", className: "btn btn-secondary", disabled: isReadOnly, text: t("settings.password_title") });

  const form = createEl("form", { className: "stack", novalidate: true }, [
    errEl,
    createEl("div", { className: "form-grid-3" }, [
      fieldWrap("set-pwd-cur", "settings.password_current", curIn),
      fieldWrap("set-pwd-new", "settings.password_new", newIn),
      fieldWrap("set-pwd-conf", "settings.password_confirm", confIn),
    ]),
    createEl("label", { className: "checkbox-field", for: "set-pwd-revoke" }, [revokeCb, createEl("span", { text: t("settings.password_revoke_sessions") })]),
    createEl("div", { className: "cluster" }, [submitBtn]),
  ]);

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (isReadOnly) return;
    errEl.hidden = true;
    if (!curIn.value || newIn.value.length < 8) return showErr(errEl, t("onboarding.password_hint"));
    if (newIn.value !== confIn.value) return showErr(errEl, t("onboarding.password_mismatch"));
    await withButtonLock(submitBtn, async () => {
      try {
        await changeSettingsPassword({ current_password: curIn.value, new_password: newIn.value, revoke_other_sessions: Boolean(revokeCb.checked) });
        curIn.value = "";
        newIn.value = "";
        confIn.value = "";
        showToast(t("settings.password_changed"), { variant: "success" });
      } catch (err) {
        showErr(errEl, errMessage(err));
      }
    });
  });

  return createEl("section", { className: "card stack", "data-guide-id": "settings-password-card" }, [
    createEl("h2", { className: "section-title", text: t("settings.password_title") }),
    form,
  ]);
}

function buildTotpCard({ ctx, isReadOnly, onRefresh }) {
  const enabled = Boolean(ctx?.totp_enabled);
  const statusBadge = createEl("span", { className: enabled ? "badge badge-success" : "badge badge-neutral", text: t(enabled ? "settings.totp_status_on" : "settings.totp_status_off") });
  const body = createEl("div", { className: "stack" });
  const errEl = alertBox();
  const cleanups = [];

  if (!enabled) {
    const setupBtn = createEl("button", { type: "button", className: "btn btn-primary", disabled: isReadOnly, text: t("settings.totp_setup_btn") });
    const setupArea = createEl("div", { className: "stack", hidden: true });
    let activeSecret = "";

    setupBtn.addEventListener("click", async () => {
      if (isReadOnly) return;
      errEl.hidden = true;
      await withButtonLock(setupBtn, async () => {
        try {
          const ch = await setupTotp();
          activeSecret = ch.secret_b32;
          const qrBox = createEl("div", { className: "totp-qr-box" });
          const svgNode = sanitizeQrSvgNode(ch.qr_svg);
          if (svgNode) qrBox.appendChild(svgNode);
          const copyBtn = createEl("button", { type: "button", className: "btn btn-secondary", text: t("settings.totp_copy_secret") });
          cleanups.push(bindCopyHelper(copyBtn, () => activeSecret));
          const codeIn = createEl("input", { type: "text", id: "set-totp-code", inputmode: "numeric", maxlength: "16", autocomplete: "one-time-code" });
          const confirmBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("settings.totp_confirm_btn") });
          const confirmForm = createEl("form", { className: "cluster", novalidate: true }, [fieldWrap("set-totp-code", "settings.totp_code_label", codeIn), confirmBtn]);
          confirmForm.addEventListener("submit", async (ev) => {
            ev.preventDefault();
            errEl.hidden = true;
            await withButtonLock(confirmBtn, async () => {
              try {
                await confirmTotp({ secret_b32: activeSecret, totp_code: codeIn.value.trim() });
                showToast(t("settings.totp_enabled_toast"), { variant: "success" });
                await onRefresh?.();
              } catch (err) {
                showErr(errEl, errMessage(err));
              }
            });
          });
          setChildren(setupArea, [
            qrBox,
            createEl("div", { className: "cluster" }, [createEl("span", { className: "text-sm text-secondary", text: t("settings.totp_secret_label") }), createEl("code", { text: ch.secret_b32 }), copyBtn]),
            confirmForm,
          ]);
          setupArea.hidden = false;
        } catch (err) {
          showErr(errEl, errMessage(err));
        }
      });
    });
    setChildren(body, [errEl, createEl("div", { className: "cluster" }, [setupBtn]), setupArea]);
  } else {
    const pwdIn = createEl("input", { type: "password", id: "set-totp-dis-pwd", maxlength: "256", disabled: isReadOnly, autocomplete: "current-password" });
    const codeIn = createEl("input", { type: "text", id: "set-totp-dis-code", inputmode: "numeric", maxlength: "16", disabled: isReadOnly, autocomplete: "one-time-code" });
    const disBtn = createEl("button", { type: "submit", className: "btn btn-danger", disabled: isReadOnly, text: t("settings.totp_disable_btn") });
    const disForm = createEl("form", { className: "stack", novalidate: true }, [
      errEl,
      createEl("p", { className: "text-xs text-secondary", text: t("settings.totp_disable_hint") }),
      createEl("div", { className: "form-grid-2" }, [fieldWrap("set-totp-dis-pwd", "settings.password_current", pwdIn), fieldWrap("set-totp-dis-code", "settings.totp_code_label", codeIn)]),
      createEl("div", { className: "cluster" }, [disBtn]),
    ]);
    disForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (isReadOnly) return;
      errEl.hidden = true;
      await withButtonLock(disBtn, async () => {
        try {
          await disableTotp({ current_password: pwdIn.value, totp_code: codeIn.value.trim() });
          showToast(t("settings.totp_disabled_toast"), { variant: "success" });
          await onRefresh?.();
        } catch (err) {
          showErr(errEl, errMessage(err));
        }
      });
    });
    setChildren(body, [disForm]);
  }

  const card = createEl("section", { className: "card stack", "data-guide-id": "settings-2fa-card" }, [
    createEl("div", { className: "cluster-between" }, [createEl("h2", { className: "section-title", text: t("settings.totp_title") }), statusBadge]),
    body,
  ]);
  return { card, cleanup: () => cleanups.forEach((fn) => fn?.()) };
}

function buildIbanCard({ ctx, dialogHost, isReadOnly, onRefresh, onNavigate }) {
  const hostDialog = dialogHost || globalThis.document?.body;
  let activeScopeUuid = null;
  const errEl = alertBox();
  const ibanIn = createEl("input", { type: "text", id: "set-iban-new", maxlength: "64", autocomplete: "off" });
  const clearCb = createEl("input", { type: "checkbox", id: "set-iban-clear" });
  const totpIn = createEl("input", { type: "text", id: "set-iban-totp", inputmode: "numeric", maxlength: "16", autocomplete: "one-time-code" });
  const pwdIn = createEl("input", { type: "password", id: "set-iban-pwd", maxlength: "256", autocomplete: "current-password" });
  const saveBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("actions.save") });

  const modalForm = createEl("form", { novalidate: true }, [
    createEl("div", { className: "dialog-body stack" }, [
      errEl,
      createEl("p", { className: "text-xs text-secondary", text: t("building.iban_stepup_hint") }),
      fieldWrap("set-iban-new", "building.iban_new_label", ibanIn),
      createEl("label", { className: "checkbox-field", for: "set-iban-clear" }, [clearCb, createEl("span", { text: t("building.iban_clear_label") })]),
      createEl("div", { className: "form-grid-2" }, [fieldWrap("set-iban-totp", "building.totp_code_label", totpIn), fieldWrap("set-iban-pwd", "building.current_password_label", pwdIn)]),
    ]),
    createEl("div", { className: "dialog-footer" }, [
      createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") }),
      saveBtn,
    ]),
  ]);

  const dialogEl = /** @type {HTMLDialogElement} */ (
    createEl("dialog", { id: "settings-iban-modal", "aria-labelledby": "settings-iban-modal-title" }, [
      createEl("div", { className: "dialog-header" }, [
        createEl("h2", { id: "settings-iban-modal-title", text: t("building.iban_modal_title") }),
        createEl("button", { type: "button", className: "btn btn-ghost btn-icon", "data-dialog-close": true, "aria-label": t("actions.close"), text: "×" }),
      ]),
      modalForm,
    ])
  );
  hostDialog?.appendChild(dialogEl);
  const teardownDialog = setupDialog(dialogEl, { closeOnBackdrop: true });

  modalForm.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (!activeScopeUuid) return;
    errEl.hidden = true;
    const clearIban = Boolean(clearCb.checked);
    const iban = ibanIn.value.trim() || null;
    if (!clearIban && !iban) return showErr(errEl, t("building.iban_required"));
    const totp = totpIn.value.trim() || null;
    const pwd = pwdIn.value || null;
    if (!totp && !pwd) return showErr(errEl, t("building.stepup_required"));
    await withButtonLock(saveBtn, async () => {
      try {
        await updateBuilding(activeScopeUuid, { iban: clearIban ? null : iban, clear_iban: clearIban, totp_code: totp, current_password: pwd });
        showToast(t("building.iban_updated"), { variant: "success" });
        closeDialog(dialogEl, "saved");
        await onRefresh?.();
      } catch (err) {
        showErr(errEl, errMessage(err));
      }
    });
  });

  const summaries = Array.isArray(ctx?.iban_summaries) ? ctx.iban_summaries : [];
  const items = summaries.map((item) => {
    const isBld = item.scope_type === "building";
    const actionBtn = createEl("button", { type: "button", className: "btn btn-secondary", disabled: isBld && isReadOnly, text: t(isBld ? "settings.iban_update_btn" : "settings.iban_manage_in_units") });
    actionBtn.addEventListener("click", () => {
      if (!isBld) return onNavigate?.("units");
      activeScopeUuid = item.scope_uuid;
      errEl.hidden = true;
      ibanIn.value = "";
      clearCb.checked = false;
      totpIn.value = "";
      pwdIn.value = "";
      openDialog(dialogEl, { returnFocusTo: actionBtn });
    });
    return createEl("div", { className: "bill-row" }, [
      createEl("div", { className: "stack" }, [
        createEl("div", { className: "cluster" }, [createEl("span", { className: "badge badge-neutral", text: t(isBld ? "settings.iban_scope_building" : "settings.iban_scope_owner") }), createEl("strong", { text: item.label })]),
        createEl("span", { className: "text-sm text-secondary", text: item.has_iban && item.iban_masked ? t("settings.iban_masked", { value: item.iban_masked }) : t("settings.iban_none") }),
      ]),
      actionBtn,
    ]);
  });

  const card = createEl("section", { className: "card stack", "data-guide-id": "settings-iban-card" }, [
    createEl("h2", { className: "section-title", text: t("settings.iban_title") }),
    items.length > 0 ? createEl("div", { className: "stack" }, items) : createEl("p", { className: "text-sm text-secondary", text: t("settings.iban_none") }),
  ]);
  return {
    card,
    cleanup: () => {
      teardownDialog();
      dialogEl.remove();
    },
  };
}

export function renderSettingsProfileTab({ host, ctx, store, dialogHost = null, isReadOnly = false, onRefresh = null, onNavigate = null }) {
  if (!host) return () => {};
  const profileCard = buildProfileCard({ ctx, store, isReadOnly, onRefresh });
  const passwordCard = buildPasswordCard({ isReadOnly });
  const totp = buildTotpCard({ ctx, isReadOnly, onRefresh });
  const iban = buildIbanCard({ ctx, dialogHost, isReadOnly, onRefresh, onNavigate });
  setChildren(host, [createEl("div", { className: "stack" }, [profileCard, passwordCard, totp.card, iban.card])]);
  return () => {
    totp.cleanup();
    iban.cleanup();
  };
}
