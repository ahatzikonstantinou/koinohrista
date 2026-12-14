/**
 * Koinohrista v2 — Lazy Heating Oil Bidirectional & What-If View (Vanilla ES6+).
 * Implements bidirectional calculation (Liters × Price/Liter ↔ Total Cost) with
 * mobile comma normalization (`type="text" inputmode="decimal"` + `parseDecimalInput()`),
 * live `<output>` elements, debounced `POST /api/v2/ui/heating-oil/what-if` preview,
 * Zero Dead UI `has_oil_tank` guard, and `data-guide-id` hooks in the main DOM.
 */

import { ApiError, previewHeatingOilWhatIf } from "../core/api.js";
import { formatLocalizedMonth, getLanguage, onLanguageChange, t } from "../core/i18n.js";
import { createEl, renderSkeleton, setChildren } from "../core/ui_primitives.js";
import { formatDecimalDisplay, parseDecimalInput } from "../utils.js";
import {
  FIELD_SPECS,
  formatFieldForInput,
  renderDisabledOilView,
  renderIdleOilPreview,
  renderOilOutputs,
  renderOilWhatIfPreview,
} from "./_heating_oil_renderers.js";

const DEBOUNCE_MS = 280;
const INCOMPLETE_DECIMAL_RE = /^[+-]?\d+[.,]$/;

function parsePositiveDecimal(raw) {
  const normalized = parseDecimalInput(raw);
  if (normalized === null) {
    return null;
  }
  const num = Number(normalized);
  return Number.isFinite(num) && num > 0 ? normalized : null;
}

function computeLocalThirdField(userFields, parsed) {
  if (userFields.length < 2) {
    return null;
  }
  const active = new Set(userFields.slice(-2));
  if (active.has("liters") && active.has("unit_price")) {
    const val = Number(parsed.liters) * Number(parsed.unit_price);
    return Number.isFinite(val) && val > 0 ? { field: "total_cost", value: val.toFixed(2) } : null;
  }
  if (active.has("liters") && active.has("total_cost")) {
    const val = Number(parsed.total_cost) / Number(parsed.liters);
    return Number.isFinite(val) && val > 0 ? { field: "unit_price", value: val.toFixed(4) } : null;
  }
  if (active.has("unit_price") && active.has("total_cost")) {
    const val = Number(parsed.total_cost) / Number(parsed.unit_price);
    return Number.isFinite(val) && val > 0 ? { field: "liters", value: val.toFixed(2) } : null;
  }
  return null;
}

/**
 * Mount the lazy Heating Oil Bidirectional & What-If View inside `root`.
 *
 * @param {{ root: HTMLElement, store: any, navigate?: (viewId: string) => void }} ctx
 * @returns {Promise<() => void>}
 */
export async function mount({ root, store, navigate }) {
  const initialState = store.getState();
  if (!initialState.hasOilTank) {
    renderDisabledOilView(root, initialState, navigate);
    const unsubLang = onLanguageChange(() => renderDisabledOilView(root, store.getState(), navigate));
    return () => unsubLang();
  }

  let unmounted = false;
  let debounceTimer = null;
  let activeController = null;
  let recentUserFields = [];
  let computedField = "none";
  let lastPreview = null;
  let localValues = { liters: null, unit_price: null, total_cost: null };

  const headerSubEl = createEl("div", { className: "text-sm text-secondary" });
  const headerBadgeEl = createEl("span", { className: "badge badge-info", text: t("heating_oil_whatif.what_if_badge") });
  const clearBtn = createEl("button", { type: "button", className: "btn btn-ghost", text: t("heating_oil_whatif.clear_inputs") });
  const titleEl = createEl("h1", { text: t("heating_oil_whatif.title") });
  const subtitleEl = createEl("p", { className: "text-secondary", text: t("heating_oil_whatif.subtitle") });
  const hintEl = createEl("p", { className: "field-hint", text: t("heating_oil_whatif.calculate_hint") });
  const errorAlertEl = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });

  const labelEls = {};
  const inputEls = {};
  const fieldWraps = FIELD_SPECS.map((spec) => {
    const labelEl = createEl("label", { for: spec.inputId, text: t(spec.labelKey) });
    const inputEl = /** @type {HTMLInputElement} */ (
      createEl("input", {
        type: "text",
        inputmode: "decimal",
        id: spec.inputId,
        autocomplete: "off",
        "data-guide-id": spec.guideId,
        placeholder: t(spec.placeholderKey),
      })
    );
    labelEls[spec.key] = labelEl;
    inputEls[spec.key] = inputEl;
    return createEl("div", { className: "field", style: { marginBlockEnd: "0" } }, [labelEl, inputEl]);
  });

  const outputsHostEl = createEl("div", { className: "summary-metrics", "data-guide-id": "heating-oil-outputs" });
  const previewHostEl = createEl("section", { className: "card stack", "data-guide-id": "heating-oil-whatif-preview" });

  const formEl = createEl("form", { className: "stack", novalidate: true }, [
    subtitleEl,
    createEl("div", { className: "oil-calculator-grid" }, fieldWraps),
    hintEl,
    errorAlertEl,
    outputsHostEl,
  ]);

  const toolbarEl = createEl("section", { className: "view-toolbar", "data-guide-id": "heating-oil-header" }, [
    createEl("div", {}, [titleEl, createEl("div", { className: "cluster" }, [headerSubEl, headerBadgeEl])]),
    createEl("div", { className: "cluster" }, [clearBtn]),
  ]);

  setChildren(root, [
    createEl("div", { className: "stack" }, [
      toolbarEl,
      createEl("section", { className: "card stack", "data-guide-id": "heating-oil-calculator" }, [formEl]),
      previewHostEl,
    ]),
  ]);

  function showInlineError(msg) {
    errorAlertEl.textContent = msg || "";
    errorAlertEl.hidden = !msg;
  }

  function updateHeaderPeriod() {
    const state = store.getState();
    const periodLabel = `${formatLocalizedMonth(state.month, getLanguage())} ${state.year}`;
    headerSubEl.textContent = state.buildingName ? `${state.buildingName} · ${periodLabel}` : periodLabel;
  }

  function syncOutputs() {
    const state = store.getState();
    renderOilOutputs(outputsHostEl, {
      values: lastPreview || localValues,
      computedField: lastPreview?.computed_field || computedField,
      currency: lastPreview?.currency || state.baseCurrency || "EUR",
      lang: getLanguage(),
    });
  }

  function syncPreview() {
    if (lastPreview) {
      renderOilWhatIfPreview(previewHostEl, lastPreview, store.getState().baseCurrency, getLanguage());
    } else {
      renderIdleOilPreview(previewHostEl);
    }
  }

  function refreshLocalizedChrome() {
    titleEl.textContent = t("heating_oil_whatif.title");
    subtitleEl.textContent = t("heating_oil_whatif.subtitle");
    headerBadgeEl.textContent = t("heating_oil_whatif.what_if_badge");
    clearBtn.textContent = t("heating_oil_whatif.clear_inputs");
    hintEl.textContent = t("heating_oil_whatif.calculate_hint");
    updateHeaderPeriod();

    const lang = getLanguage();
    for (const spec of FIELD_SPECS) {
      labelEls[spec.key].textContent = t(spec.labelKey);
      inputEls[spec.key].placeholder = t(spec.placeholderKey);
      if (spec.key === computedField && lastPreview?.[spec.key] !== undefined) {
        inputEls[spec.key].value = formatFieldForInput(spec.key, lastPreview[spec.key], lang);
      } else {
        const parsed = parsePositiveDecimal(inputEls[spec.key].value);
        if (parsed !== null) {
          inputEls[spec.key].value = formatDecimalDisplay(parsed, lang, { maximumFractionDigits: 4 });
        }
      }
    }
    syncOutputs();
    syncPreview();
  }

  function cancelPendingRequest() {
    if (debounceTimer !== null) {
      clearTimeout(debounceTimer);
      debounceTimer = null;
    }
    activeController?.abort();
    activeController = null;
  }

  async function runWhatIfRequest(payloadFields) {
    const state = store.getState();
    if (unmounted || !state.buildingUuid) {
      return;
    }
    if (!state.hasOilTank) {
      renderDisabledOilView(root, state, navigate);
      return;
    }

    activeController?.abort();
    const controller = new AbortController();
    activeController = controller;
    renderSkeleton(previewHostEl, 3, "line");

    const { year, month } = store.getPeriod();
    try {
      const result = await previewHeatingOilWhatIf(
        { building_uuid: state.buildingUuid, year, month, ...payloadFields },
        { signal: controller.signal },
      );
      if (unmounted || controller.signal.aborted) {
        return;
      }
      lastPreview = result;
      computedField = result.computed_field || "none";
      localValues = {
        liters: String(result.liters),
        unit_price: String(result.unit_price),
        total_cost: String(result.total_cost),
      };
      if (
        computedField !== "none" &&
        inputEls[computedField] &&
        globalThis.document?.activeElement !== inputEls[computedField]
      ) {
        inputEls[computedField].value = formatFieldForInput(computedField, result[computedField], getLanguage());
      }
      showInlineError("");
      syncOutputs();
      syncPreview();
    } catch (err) {
      if (unmounted || (err instanceof ApiError && (err.isAborted || err.isAuthError))) {
        return;
      }
      if (err instanceof ApiError && err.status === 400) {
        cancelPendingRequest();
        renderDisabledOilView(root, store.getState(), navigate);
        return;
      }
      showInlineError(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"));
      renderIdleOilPreview(previewHostEl);
    }
  }

  function evaluateInputs({ immediate = false, allowIncomplete = true } = {}) {
    recentUserFields = recentUserFields.filter((f) => inputEls[f].value.trim() !== "").slice(-2);

    const parsedByField = {};
    for (const field of recentUserFields) {
      const raw = inputEls[field].value.trim();
      if (allowIncomplete && INCOMPLETE_DECIMAL_RE.test(raw)) {
        cancelPendingRequest();
        return;
      }
      const parsed = parsePositiveDecimal(raw);
      if (parsed === null) {
        cancelPendingRequest();
        lastPreview = null;
        computedField = "none";
        localValues = { liters: null, unit_price: null, total_cost: null };
        showInlineError(t("heating_oil_whatif.invalid_numbers"));
        syncOutputs();
        syncPreview();
        return;
      }
      parsedByField[field] = parsed;
    }

    showInlineError("");
    if (recentUserFields.length < 2) {
      cancelPendingRequest();
      if (computedField !== "none" && inputEls[computedField]) {
        inputEls[computedField].value = "";
      }
      computedField = "none";
      lastPreview = null;
      localValues = {
        liters: parsedByField.liters || null,
        unit_price: parsedByField.unit_price || null,
        total_cost: parsedByField.total_cost || null,
      };
      syncOutputs();
      syncPreview();
      return;
    }

    const derived = computeLocalThirdField(recentUserFields, parsedByField);
    computedField = derived ? derived.field : "none";
    localValues = {
      liters: parsedByField.liters || (derived?.field === "liters" ? derived.value : null),
      unit_price: parsedByField.unit_price || (derived?.field === "unit_price" ? derived.value : null),
      total_cost: parsedByField.total_cost || (derived?.field === "total_cost" ? derived.value : null),
    };
    if (derived && globalThis.document?.activeElement !== inputEls[derived.field]) {
      inputEls[derived.field].value = formatFieldForInput(derived.field, derived.value, getLanguage());
    }
    lastPreview = null;
    syncOutputs();

    cancelPendingRequest();
    if (immediate) {
      runWhatIfRequest(parsedByField);
    } else {
      debounceTimer = setTimeout(() => {
        debounceTimer = null;
        runWhatIfRequest(parsedByField);
      }, DEBOUNCE_MS);
    }
  }

  for (const spec of FIELD_SPECS) {
    const inputEl = inputEls[spec.key];
    inputEl.addEventListener("input", () => {
      recentUserFields = recentUserFields.filter((f) => f !== spec.key);
      if (inputEl.value.trim() !== "") {
        recentUserFields = [...recentUserFields, spec.key].slice(-2);
      }
      evaluateInputs({ immediate: false, allowIncomplete: true });
    });
    inputEl.addEventListener("blur", () => {
      if (inputEl.value.trim() !== "") {
        evaluateInputs({ immediate: true, allowIncomplete: false });
      }
    });
  }

  formEl.addEventListener("submit", (event) => {
    event.preventDefault();
    evaluateInputs({ immediate: true, allowIncomplete: false });
  });

  clearBtn.addEventListener("click", () => {
    cancelPendingRequest();
    recentUserFields = [];
    computedField = "none";
    lastPreview = null;
    localValues = { liters: null, unit_price: null, total_cost: null };
    for (const spec of FIELD_SPECS) {
      inputEls[spec.key].value = "";
    }
    showInlineError("");
    syncOutputs();
    syncPreview();
  });

  const unsubPeriod = store.on("periodChanged", () => {
    updateHeaderPeriod();
    if (recentUserFields.length === 2) {
      evaluateInputs({ immediate: true, allowIncomplete: false });
    }
  });
  const unsubLang = onLanguageChange(() => refreshLocalizedChrome());

  updateHeaderPeriod();
  syncOutputs();
  syncPreview();

  return () => {
    unmounted = true;
    cancelPendingRequest();
    unsubPeriod();
    unsubLang();
  };
}

export default mount;
