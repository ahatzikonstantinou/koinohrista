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
let propertyCountries = [];

function showError(message) {
  const box = byId("setup-error");
  box.textContent = message;
  box.hidden = !message;
}

function addPropertySelect(id, labelKey, options) {
  const field = doc.createElement("div");
  field.className = "field";
  const label = doc.createElement("label");
  label.htmlFor = id;
  label.dataset.i18n = labelKey;
  const select = doc.createElement("select");
  select.id = id;
  select.required = true;
  const prompt = doc.createElement("option");
  prompt.value = "";
  prompt.disabled = true;
  prompt.selected = true;
  prompt.dataset.i18n = "onboarding.property_select";
  select.append(prompt);
  for (const [value, name] of options) {
    const option = doc.createElement("option");
    option.value = value;
    option.textContent = name;
    select.append(option);
  }
  field.append(label, select);
  byId("setup-jurisdiction").append(field);
  hydrateDom(field);
  return select;
}

function selectedChoice(choices, id, key) {
  if (choices.length === 1) return choices[0];
  return choices.find((choice) => choice[key] === byId(id)?.value);
}

function selectedCountry() {
  return selectedChoice(propertyCountries, "property-country", "country_code");
}

function selectedSubdivision() {
  return selectedChoice(selectedCountry()?.subdivisions ?? [], "property-subdivision", "subdivision");
}

function renderTimeZones() {
  byId("property-time-zone")?.closest(".field").remove();
  const zones = selectedSubdivision()?.time_zones ?? [];
  if (zones.length > 1) {
    addPropertySelect("property-time-zone", "onboarding.property_time_zone_label",
      zones.map((zone) => [zone, zone]));
  }
  byId("setup-jurisdiction").hidden = !byId("setup-jurisdiction").childElementCount;
}

function renderSubdivisions() {
  byId("property-subdivision")?.closest(".field").remove();
  const subdivisions = selectedCountry()?.subdivisions ?? [];
  if (subdivisions.length > 1) {
    const select = addPropertySelect("property-subdivision", "onboarding.property_subdivision_label",
      subdivisions.map(({ subdivision }) => [subdivision, subdivision]));
    select.addEventListener("change", renderTimeZones);
  }
  renderTimeZones();
}

function localizeCountries() {
  const select = byId("property-country");
  if (!select) return;
  const names = new Intl.DisplayNames([getLanguage()], { type: "region", fallback: "none" });
  for (const [index, country] of propertyCountries.entries()) {
    const code = country.country_code;
    select.options[index + 1].textContent =
      (code.length === 2 ? names.of(code) : null) ?? country.country_name;
  }
}

function renderPropertyCountries() {
  if (propertyCountries.length > 1) {
    const select = addPropertySelect("property-country", "onboarding.property_country_label",
      propertyCountries.map(({ country_code, country_name }) => [country_code, country_name]));
    select.addEventListener("change", renderSubdivisions);
    localizeCountries();
  }
  renderSubdivisions();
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
  const country = selectedCountry();
  const region = selectedSubdivision();
  return {
    organization_name: byId("setup-organization").value.trim(),
    email: byId("setup-email").value.trim(),
    password: byId("setup-password").value,
    ui_language: byId("setup-language").value,
    property_country_code: country.country_code,
    property_subdivision: region.subdivision,
    property_time_zone: byId("property-time-zone")?.value ?? region.time_zones[0],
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
  localizeCountries();
  if (mode) doc.title = t(`onboarding.${mode === "setup" ? "setup" : "register"}_title`);
}

async function init() {
  await setLanguage(getLanguage(), { hydrate: true });
  byId("setup-language").value = getLanguage();
  byId("setup-language").addEventListener("change", onLanguageChange);
  byId("setup-form").addEventListener("submit", onSubmit);
  try {
    const status = await fetchSetupStatus();
    propertyCountries = status?.property_jurisdiction_options ?? [];
    if (!propertyCountries.length) {
      showError(t("onboarding.setup_unavailable"));
      return;
    }
    renderPropertyCountries();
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
