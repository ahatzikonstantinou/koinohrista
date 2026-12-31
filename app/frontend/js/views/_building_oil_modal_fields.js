import { t } from "../core/i18n.js";
import { createEl, setupDialog } from "../core/ui_primitives.js";
import { formatDecimalDisplay, parseDecimalInput } from "../utils.js";

export function getTankConversion(tankDimensions) {
  const lenCm = Number(tankDimensions?.lengthCm || 0);
  const widCm = Number(tankDimensions?.widthCm || 0);
  const hasDims = lenCm > 0 && widCm > 0;
  return { lenCm, widCm, hasDims, factor: hasDims ? (lenCm * widCm) / 1000 : 0 };
}

export function formatTankDimensionsText(tankDimensions, lang) {
  const { lenCm, widCm } = getTankConversion(tankDimensions);
  const dimParts = [];
  if (lenCm > 0) dimParts.push(`${t("building.oil_length_label")}: ${formatDecimalDisplay(lenCm, lang, { decimals: 1 })} cm`);
  if (widCm > 0) dimParts.push(`${t("building.oil_width_label")}: ${formatDecimalDisplay(widCm, lang, { decimals: 1 })} cm`);
  return dimParts.join(" · ");
}

export function createCalcIconSvg() {
  const svgNs = ["http:", "", "www.w3.org", "2000", "svg"].join("/");
  const mk = (tag, map) => {
    const el = document.createElementNS(svgNs, tag);
    for (const [k, v] of Object.entries(map)) el.setAttribute(k, v);
    return el;
  };
  const svg = mk("svg", {
    viewBox: "0 0 24 24", width: "16", height: "16", fill: "none",
    stroke: "currentColor", "stroke-width": "2", "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true",
  });
  svg.appendChild(mk("rect", { x: "4", y: "2", width: "16", height: "20", rx: "2" }));
  svg.appendChild(mk("line", { x1: "8", y1: "6", x2: "16", y2: "6" }));
  for (const [cx, cy] of [["8", "11"], ["12", "11"], ["16", "11"], ["8", "15"], ["12", "15"], ["16", "15"], ["8", "19"], ["12", "19"], ["16", "19"]]) {
    svg.appendChild(mk("circle", { cx, cy, r: "0.75", fill: "currentColor", stroke: "none" }));
  }
  return svg;
}

export function bindBidirectionalTankInputs(cmInput, litersInput, factor, lang) {
  if (!factor || factor <= 0) return;
  cmInput.addEventListener("input", () => {
    const parsedH = parseDecimalInput(cmInput.value.trim());
    if (parsedH === null) {
      litersInput.value = "";
      return;
    }
    const computedL = Number(parsedH) * factor;
    litersInput.value = Number.isFinite(computedL) && computedL >= 0
      ? formatDecimalDisplay(computedL, lang, { decimals: 2 })
      : "";
  });
  litersInput.addEventListener("input", () => {
    const parsedL = parseDecimalInput(litersInput.value.trim());
    if (parsedL === null) {
      cmInput.value = "";
      return;
    }
    const computedH = Number(parsedL) / factor;
    cmInput.value = Number.isFinite(computedH) && computedH >= 0
      ? formatDecimalDisplay(computedH, lang, { decimals: 1 })
      : "";
  });
}

export function formatInitialLiters(balance, hasDims, factor, lang) {
  if (balance?.liters != null) {
    return formatDecimalDisplay(balance.liters, lang, { decimals: 2 });
  }
  if (balance?.level_cm != null && hasDims) {
    return formatDecimalDisplay(Number(balance.level_cm) * factor, lang, { decimals: 2 });
  }
  return "";
}

export function makeField(id, labelKey, inputEl) {
  return createEl("div", { className: "field" }, [
    createEl("label", { for: id, text: t(labelKey) }),
    inputEl,
  ]);
}

export function makeCalcField(id, labelKey, inputEl, onCalculate) {
  const calcLabel = t("heating_oil_whatif.calculate_field", { field: t(labelKey) });
  const calcBtn = createEl(
    "button",
    {
      type: "button",
      className: "btn btn-secondary btn-icon oil-calc-field-btn",
      "aria-label": calcLabel,
      title: calcLabel,
      onClick: onCalculate,
    },
    [createCalcIconSvg()],
  );
  return createEl("div", { className: "field" }, [
    createEl("label", { for: id, text: t(labelKey) }),
    createEl("div", { className: "oil-input-row" }, [inputEl, calcBtn]),
  ]);
}

export function buildDialogShell({ dialogHost, dialogId, titleId, formId, defaultTitle = "" }) {
  const titleEl = createEl("h2", { id: titleId, ...(defaultTitle ? { text: defaultTitle } : {}) });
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
  const saveBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("actions.save") });
  const formEl = /** @type {HTMLFormElement} */ (
    createEl("form", { id: formId, novalidate: true }, [
      bodyEl,
      createEl("div", { className: "dialog-footer" }, [cancelBtn, saveBtn]),
    ])
  );
  const dialogEl = /** @type {HTMLDialogElement} */ (
    createEl("dialog", { id: dialogId, "aria-labelledby": titleId }, [
      createEl("div", { className: "dialog-header" }, [titleEl, closeBtn]),
      formEl,
    ])
  );
  dialogHost.appendChild(dialogEl);
  const teardown = setupDialog(dialogEl, { closeOnBackdrop: true });
  const showError = (msg) => {
    errorEl.textContent = msg || "";
    errorEl.hidden = !msg;
  };
  return { dialogEl, formEl, titleEl, errorEl, bodyEl, saveBtn, showError, teardown };
}
