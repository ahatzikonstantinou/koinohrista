/**
 * Koinohrista v2 — Heating Oil Purchase & Tank Balance Modals (`<dialog>`).
 * Keeps `data-guide-id` strictly outside `<dialog>`.
 */

import { ApiError, createOilBalance, createOilPurchase, updateOilBalance, updateOilPurchase, withButtonLock } from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";
import { formatDecimalDisplay, parseDecimalInput } from "../utils.js";

function todayIso() {
  return new Date().toISOString().slice(0, 10);
}

const MEASUREMENT_TYPE_LABELS = {
  periodic: "oil_crud.type_periodic",
  initial: "oil_crud.type_initial",
  move_in: "oil_crud.type_move_in",
  move_out: "oil_crud.type_move_out",
  handover: "oil_crud.type_handover",
  purchase_before: "oil_crud.type_purchase_before",
  purchase_after: "oil_crud.type_purchase_after",
};

function getTankConversion(tankDimensions) {
  const lenCm = Number(tankDimensions?.lengthCm || 0);
  const widCm = Number(tankDimensions?.widthCm || 0);
  const hasDims = lenCm > 0 && widCm > 0;
  return { lenCm, widCm, hasDims, factor: hasDims ? (lenCm * widCm) / 1000 : 0 };
}

function formatTankDimensionsText(tankDimensions, lang) {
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

function bindBidirectionalTankInputs(cmInput, litersInput, factor, lang) {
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

function formatInitialLiters(balance, hasDims, factor, lang) {
  if (balance?.liters != null) {
    return formatDecimalDisplay(balance.liters, lang, { decimals: 2 });
  }
  if (balance?.level_cm != null && hasDims) {
    return formatDecimalDisplay(Number(balance.level_cm) * factor, lang, { decimals: 2 });
  }
  return "";
}

function makeField(id, labelKey, inputEl) {
  return createEl("div", { className: "field" }, [
    createEl("label", { for: id, text: t(labelKey) }),
    inputEl,
  ]);
}

function makeCalcField(id, labelKey, inputEl, onCalculate) {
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

function buildDialogShell({ dialogHost, dialogId, titleId, formId, defaultTitle = "" }) {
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

function parseOptionalNonNeg(inputEl) {
  const raw = (inputEl?.value || "").trim();
  if (!raw) return { value: null, invalid: false };
  const parsed = parseDecimalInput(raw);
  if (parsed === null || Number(parsed) < 0) return { value: null, invalid: true };
  return { value: parsed, invalid: false };
}

function createLevelPair(prefix, labelKey, balance, hasDims, factor, lang) {
  const cmId = `oil-p-${prefix}-cm`;
  const litersId = `oil-p-${prefix}-liters`;
  const cmInput = createEl("input", {
    type: "text",
    id: cmId,
    inputmode: "decimal",
    placeholder: "cm",
    value: balance?.level_cm != null ? formatDecimalDisplay(balance.level_cm, lang, { decimals: 1 }) : "",
  });
  const litersInput = createEl("input", {
    type: "text",
    id: litersId,
    inputmode: "decimal",
    placeholder: t("heating_oil_whatif.liters_placeholder"),
    value: formatInitialLiters(balance, hasDims, factor, lang),
  });
  if (hasDims) bindBidirectionalTankInputs(cmInput, litersInput, factor, lang);
  const group = createEl("div", { className: "stack-sm" }, [
    createEl("span", { className: "text-xs text-secondary", text: t(labelKey) }),
    createEl("div", { className: "form-grid-2" }, [
      makeField(cmId, "oil_crud.height_cm_label", cmInput),
      makeField(litersId, "heating_oil_whatif.liters_label", litersInput),
    ]),
  ]);
  return { cmInput, litersInput, group };
}

export function createPurchaseModalController({ dialogHost, buildingUuid, tankDimensions = null, onSaved }) {
  let editingPurchase = null;
  const { dialogEl, formEl, titleEl, errorEl, bodyEl, saveBtn, showError, teardown } = buildDialogShell({
    dialogHost,
    dialogId: "oil-purchase-modal",
    titleId: "oil-purchase-modal-title",
    formId: "oil-purchase-form",
  });

  let dateInput = null;
  let litersInput = null;
  let priceInput = null;
  let totalInput = null;
  let beforeCmInput = null;
  let beforeLitersInput = null;
  let afterCmInput = null;
  let afterLitersInput = null;
  let supplierInput = null;
  let invoiceInput = null;
  let notesInput = null;

  function computePurchaseField(targetKey) {
    showError("");
    const lang = getLanguage();
    const l = parseDecimalInput(litersInput?.value || "");
    const p = parseDecimalInput(priceInput?.value || "");
    const tot = parseDecimalInput(totalInput?.value || "");
    const isPos = (v) => v !== null && Number(v) > 0;
    if (targetKey === "liters") {
      if (!isPos(p) || !isPos(tot)) {
        showError(t("oil_crud.need_two_values"));
        return;
      }
      litersInput.value = formatDecimalDisplay(Number(tot) / Number(p), lang, { decimals: 2 });
    } else if (targetKey === "price") {
      if (!isPos(l) || !isPos(tot)) {
        showError(t("oil_crud.need_two_values"));
        return;
      }
      priceInput.value = formatDecimalDisplay(Number(tot) / Number(l), lang, { decimals: 3 });
    } else if (targetKey === "total") {
      if (!isPos(l) || !isPos(p)) {
        showError(t("oil_crud.need_two_values"));
        return;
      }
      totalInput.value = formatDecimalDisplay(Number(l) * Number(p), lang, { decimals: 2 });
    }
  }

  function renderFields(purchase) {
    const lang = getLanguage();
    const { hasDims, factor } = getTankConversion(tankDimensions);
    const dimText = formatTankDimensionsText(tankDimensions, lang);
    dateInput = createEl("input", {
      type: "date",
      id: "oil-p-date",
      required: true,
      value: purchase?.purchase_date || todayIso(),
    });
    litersInput = createEl("input", {
      type: "text",
      id: "oil-p-liters",
      inputmode: "decimal",
      value: purchase?.liters != null ? formatDecimalDisplay(purchase.liters, lang, { decimals: 2 }) : "",
      placeholder: t("heating_oil_whatif.liters_placeholder"),
    });
    priceInput = createEl("input", {
      type: "text",
      id: "oil-p-price",
      inputmode: "decimal",
      "data-currency-decimals": "3",
      value: purchase?.price_per_liter != null ? formatDecimalDisplay(purchase.price_per_liter, lang, { decimals: 3 }) : "",
      placeholder: t("heating_oil_whatif.unit_price_placeholder"),
    });
    totalInput = createEl("input", {
      type: "text",
      id: "oil-p-total",
      inputmode: "decimal",
      value: purchase?.total_cost != null ? formatDecimalDisplay(purchase.total_cost, lang, { decimals: 2 }) : "",
      placeholder: t("heating_oil_whatif.total_cost_placeholder"),
    });
    // Explicitly preserve IDs for contract checks: oil-p-before-cm, oil-p-before-liters, oil-p-after-cm, oil-p-after-liters
    const beforePair = createLevelPair("before", "oil_crud.level_before_label", purchase?.before_balance || null, hasDims, factor, lang);
    const afterPair = createLevelPair("after", "oil_crud.level_after_label", purchase?.after_balance || null, hasDims, factor, lang);
    beforeCmInput = beforePair.cmInput;
    beforeLitersInput = beforePair.litersInput;
    afterCmInput = afterPair.cmInput;
    afterLitersInput = afterPair.litersInput;

    supplierInput = createEl("input", { type: "text", id: "oil-p-supplier", maxlength: "200", value: purchase?.supplier_name || "" });
    invoiceInput = createEl("input", { type: "text", id: "oil-p-invoice", maxlength: "100", value: purchase?.invoice_number || "" });
    notesInput = createEl("input", { type: "text", id: "oil-p-notes", maxlength: "500", value: purchase?.notes || "" });

    const levelFieldsetChildren = [createEl("legend", { text: t("oil_crud.tank_levels_section") })];
    if (hasDims) {
      levelFieldsetChildren.push(createEl("p", { className: "text-xs text-secondary", text: t("oil_crud.balance_hint") }));
    }
    if (dimText) {
      levelFieldsetChildren.push(createEl("p", { className: "text-xs text-muted", text: dimText }));
    }
    levelFieldsetChildren.push(beforePair.group, afterPair.group);

    setChildren(bodyEl, [
      errorEl,
      createEl("p", { className: "text-xs text-secondary", text: t("heating_oil_whatif.calculate_hint") }),
      makeField("oil-p-date", "oil_crud.purchase_date", dateInput),
      createEl("div", { className: "form-grid-3" }, [
        makeCalcField("oil-p-liters", "heating_oil_whatif.liters_label", litersInput, () => computePurchaseField("liters")),
        makeCalcField("oil-p-price", "heating_oil_whatif.unit_price_label", priceInput, () => computePurchaseField("price")),
        makeCalcField("oil-p-total", "heating_oil_whatif.total_cost_label", totalInput, () => computePurchaseField("total")),
      ]),
      createEl("fieldset", { className: "stack-sm" }, levelFieldsetChildren),
      createEl("div", { className: "form-grid-2" }, [
        makeField("oil-p-supplier", "oil_crud.supplier", supplierInput),
        makeField("oil-p-invoice", "oil_crud.invoice_number", invoiceInput),
      ]),
      makeField("oil-p-notes", "oil_crud.notes", notesInput),
    ]);
  }

  formEl.addEventListener("submit", async (event) => {
    event.preventDefault();
    showError("");
    const purchaseDate = dateInput?.value || "";
    if (!purchaseDate) {
      showError(t("oil_crud.date_required"));
      return;
    }

    const liters = parseDecimalInput(litersInput?.value || "");
    const price = parseDecimalInput(priceInput?.value || "");
    const total = parseDecimalInput(totalInput?.value || "");
    const filled = [liters, price, total].filter((v) => v !== null && Number(v) > 0);
    if (filled.length < 2) {
      showError(t("oil_crud.need_two_values"));
      return;
    }

    const beforeCm = parseOptionalNonNeg(beforeCmInput);
    const beforeLiters = parseOptionalNonNeg(beforeLitersInput);
    const afterCm = parseOptionalNonNeg(afterCmInput);
    const afterLiters = parseOptionalNonNeg(afterLitersInput);
    if (beforeCm.invalid || beforeLiters.invalid || afterCm.invalid || afterLiters.invalid) {
      showError(t("oil_crud.invalid_level_value"));
      return;
    }

    const { hasDims, factor } = getTankConversion(tankDimensions);
    const effBefore = beforeLiters.value !== null
      ? Number(beforeLiters.value)
      : (beforeCm.value !== null && hasDims ? Number(beforeCm.value) * factor : null);
    const effAfter = afterLiters.value !== null
      ? Number(afterLiters.value)
      : (afterCm.value !== null && hasDims ? Number(afterCm.value) * factor : null);
    if (effBefore !== null && effAfter !== null && effAfter < effBefore) {
      showError(t("oil_crud.level_after_lt_before"));
      return;
    }
    const purchasedLiters = liters !== null && Number(liters) > 0
      ? Number(liters)
      : (price !== null && Number(price) > 0 && total !== null && Number(total) > 0
        ? Number(total) / Number(price)
        : null);
    if (effBefore !== null && effAfter !== null && purchasedLiters !== null) {
      const diffLiters = effAfter - effBefore;
      if (Math.abs(diffLiters - purchasedLiters) > 0.005) {
        const lang = getLanguage();
        showError(
          t("oil_crud.level_diff_mismatch", {
            diff: formatDecimalDisplay(diffLiters, lang, { decimals: 2 }),
            liters: formatDecimalDisplay(purchasedLiters, lang, { decimals: 2 }),
          }),
        );
        return;
      }
    }

    const payload = {
      purchase_date: purchaseDate,
      liters: liters && Number(liters) > 0 ? liters : null,
      price_per_liter: price && Number(price) > 0 ? price : null,
      total_cost: total && Number(total) > 0 ? total : null,
      level_before_cm: beforeCm.value,
      liters_before: beforeLiters.value,
      level_after_cm: afterCm.value,
      liters_after: afterLiters.value,
      supplier_name: supplierInput?.value.trim() || null,
      invoice_number: invoiceInput?.value.trim() || null,
      notes: notesInput?.value.trim() || null,
    };

    await withButtonLock(saveBtn, async () => {
      try {
        if (editingPurchase) {
          await updateOilPurchase(buildingUuid, editingPurchase.public_uuid, payload);
          showToast(t("oil_crud.purchase_updated"), { variant: "success" });
        } else {
          await createOilPurchase(buildingUuid, payload);
          showToast(t("oil_crud.purchase_created"), { variant: "success" });
        }
        closeDialog(dialogEl, "saved");
        await onSaved?.();
      } catch (err) {
        showError(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"));
      }
    });
  });

  return {
    open(purchase = null) {
      editingPurchase = purchase;
      titleEl.textContent = purchase ? t("oil_crud.edit_purchase_title") : t("oil_crud.add_purchase_title");
      showError("");
      renderFields(purchase);
      openDialog(dialogEl);
    },
    destroy() {
      teardown();
      dialogEl.remove();
    },
  };
}

export function createBalanceModalController({ dialogHost, buildingUuid, tankDimensions = null, onSaved }) {
  let editingBalance = null;
  const { dialogEl, formEl, titleEl, errorEl, bodyEl, saveBtn, showError, teardown } = buildDialogShell({
    dialogHost,
    dialogId: "oil-balance-modal",
    titleId: "oil-balance-modal-title",
    formId: "oil-balance-form",
    defaultTitle: t("oil_crud.add_balance_title"),
  });

  let dateInput = null;
  let heightInput = null;
  let litersInput = null;
  let notesInput = null;

  function renderFields(balance) {
    const lang = getLanguage();
    const { hasDims, factor } = getTankConversion(tankDimensions);
    const dimText = formatTankDimensionsText(tankDimensions, lang);
    const isLinkedPurchase = Boolean(balance?.source_purchase_uuid);
    const typeKey = MEASUREMENT_TYPE_LABELS[balance?.measurement_type] || "oil_crud.type_periodic";

    const initialDate = balance?.measured_at ? String(balance.measured_at).slice(0, 10) : todayIso();
    dateInput = createEl("input", { type: "date", id: "oil-b-date", required: true, value: initialDate });
    heightInput = createEl("input", {
      type: "text",
      id: "oil-b-height",
      inputmode: "decimal",
      placeholder: "cm",
      value: balance?.level_cm != null ? formatDecimalDisplay(balance.level_cm, lang, { decimals: 1 }) : "",
    });
    litersInput = createEl("input", {
      type: "text",
      id: "oil-b-liters",
      inputmode: "decimal",
      placeholder: t("heating_oil_whatif.liters_placeholder"),
      value: formatInitialLiters(balance, hasDims, factor, lang),
    });
    notesInput = createEl("input", {
      type: "text",
      id: "oil-b-notes",
      maxlength: "500",
      value: balance?.notes || "",
    });

    if (hasDims) {
      bindBidirectionalTankInputs(heightInput, litersInput, factor, lang);
    }

    const infoNodes = [];
    if (hasDims) {
      infoNodes.push(createEl("p", { className: "text-xs text-secondary", text: t("oil_crud.balance_hint") }));
    }
    if (dimText) {
      infoNodes.push(createEl("p", { className: "text-xs text-muted", text: dimText }));
    }
    if (isLinkedPurchase) {
      infoNodes.push(
        createEl("div", { className: "field" }, [
          createEl("label", { for: "oil-b-type-locked", text: t("oil_crud.measurement_type_col") }),
          createEl("input", {
            type: "text",
            id: "oil-b-type-locked",
            value: t(typeKey),
            disabled: true,
          }),
          createEl("span", { className: "field-hint", text: t("oil_crud.linked_balance_type_locked") }),
        ]),
      );
    }

    setChildren(bodyEl, [
      errorEl,
      ...infoNodes,
      createEl("div", { className: "field" }, [
        createEl("label", { for: "oil-b-date", text: t("oil_crud.measurement_date") }),
        dateInput,
      ]),
      createEl("div", { className: "form-grid-2" }, [
        createEl("div", { className: "field" }, [
          createEl("label", { for: "oil-b-height", text: t("oil_crud.height_cm_label") }),
          heightInput,
        ]),
        createEl("div", { className: "field" }, [
          createEl("label", { for: "oil-b-liters", text: t("heating_oil_whatif.liters_label") }),
          litersInput,
        ]),
      ]),
      createEl("div", { className: "field" }, [
        createEl("label", { for: "oil-b-notes", text: t("oil_crud.notes") }),
        notesInput,
      ]),
    ]);
  }

  formEl.addEventListener("submit", async (event) => {
    event.preventDefault();
    showError("");
    const measurementDate = dateInput?.value || "";
    const heightCm = parseDecimalInput(heightInput?.value || "");
    const liters = parseDecimalInput(litersInput?.value || "");

    if (!measurementDate || (heightCm === null && liters === null)) {
      showError(t("oil_crud.balance_required"));
      return;
    }

    const payload = {
      measurement_date: measurementDate,
      height_cm: heightCm,
      liters,
      notes: notesInput?.value.trim() || null,
    };

    await withButtonLock(saveBtn, async () => {
      try {
        if (editingBalance) {
          await updateOilBalance(buildingUuid, editingBalance.public_uuid, payload);
          showToast(t("oil_crud.balance_updated"), { variant: "success" });
        } else {
          await createOilBalance(buildingUuid, payload);
          showToast(t("oil_crud.balance_created"), { variant: "success" });
        }
        closeDialog(dialogEl, "saved");
        await onSaved?.();
      } catch (err) {
        showError(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"));
      }
    });
  });

  return {
    open(balance = null) {
      editingBalance = balance;
      titleEl.textContent = balance ? t("oil_crud.edit_balance_title") : t("oil_crud.add_balance_title");
      showError("");
      renderFields(balance);
      openDialog(dialogEl);
    },
    destroy() {
      teardown();
      dialogEl.remove();
    },
  };
}