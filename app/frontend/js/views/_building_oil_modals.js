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

export function createPurchaseModalController({ dialogHost, buildingUuid, onSaved }) {
  let editingPurchase = null;
  const titleEl = createEl("h2", { id: "oil-purchase-modal-title" });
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
    createEl("form", { id: "oil-purchase-form", novalidate: true }, [
      bodyEl,
      createEl("div", { className: "dialog-footer" }, [cancelBtn, saveBtn]),
    ])
  );
  const dialogEl = /** @type {HTMLDialogElement} */ (
    createEl("dialog", { id: "oil-purchase-modal", "aria-labelledby": "oil-purchase-modal-title" }, [
      createEl("div", { className: "dialog-header" }, [titleEl, closeBtn]),
      formEl,
    ])
  );
  dialogHost.appendChild(dialogEl);
  const teardown = setupDialog(dialogEl, { closeOnBackdrop: true });

  let dateInput = null;
  let litersInput = null;
  let priceInput = null;
  let totalInput = null;
  let supplierInput = null;
  let invoiceInput = null;
  let notesInput = null;

  function showError(msg) {
    errorEl.textContent = msg || "";
    errorEl.hidden = !msg;
  }

  function renderFields(purchase) {
    const lang = getLanguage();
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
      value:
        purchase?.price_per_liter != null
          ? formatDecimalDisplay(purchase.price_per_liter, lang, { decimals: 4 })
          : "",
      placeholder: t("heating_oil_whatif.unit_price_placeholder"),
    });
    totalInput = createEl("input", {
      type: "text",
      id: "oil-p-total",
      inputmode: "decimal",
      value: purchase?.total_cost != null ? formatDecimalDisplay(purchase.total_cost, lang, { decimals: 2 }) : "",
      placeholder: t("heating_oil_whatif.total_cost_placeholder"),
    });
    supplierInput = createEl("input", {
      type: "text",
      id: "oil-p-supplier",
      maxlength: "200",
      value: purchase?.supplier_name || "",
    });
    invoiceInput = createEl("input", {
      type: "text",
      id: "oil-p-invoice",
      maxlength: "100",
      value: purchase?.invoice_number || "",
    });
    notesInput = createEl("input", {
      type: "text",
      id: "oil-p-notes",
      maxlength: "500",
      value: purchase?.notes || "",
    });

    setChildren(bodyEl, [
      errorEl,
      createEl("p", { className: "text-xs text-secondary", text: t("heating_oil_whatif.calculate_hint") }),
      createEl("div", { className: "field" }, [
        createEl("label", { for: "oil-p-date", text: t("oil_crud.purchase_date") }),
        dateInput,
      ]),
      createEl("div", { className: "form-grid-3" }, [
        createEl("div", { className: "field" }, [
          createEl("label", { for: "oil-p-liters", text: t("heating_oil_whatif.liters_label") }),
          litersInput,
        ]),
        createEl("div", { className: "field" }, [
          createEl("label", { for: "oil-p-price", text: t("heating_oil_whatif.unit_price_label") }),
          priceInput,
        ]),
        createEl("div", { className: "field" }, [
          createEl("label", { for: "oil-p-total", text: t("heating_oil_whatif.total_cost_label") }),
          totalInput,
        ]),
      ]),
      createEl("div", { className: "form-grid-2" }, [
        createEl("div", { className: "field" }, [
          createEl("label", { for: "oil-p-supplier", text: t("oil_crud.supplier") }),
          supplierInput,
        ]),
        createEl("div", { className: "field" }, [
          createEl("label", { for: "oil-p-invoice", text: t("oil_crud.invoice_number") }),
          invoiceInput,
        ]),
      ]),
      createEl("div", { className: "field" }, [
        createEl("label", { for: "oil-p-notes", text: t("oil_crud.notes") }),
        notesInput,
      ]),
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

    const payload = {
      purchase_date: purchaseDate,
      liters: liters && Number(liters) > 0 ? liters : null,
      price_per_liter: price && Number(price) > 0 ? price : null,
      total_cost: total && Number(total) > 0 ? total : null,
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
  const titleEl = createEl("h2", { id: "oil-balance-modal-title", text: t("oil_crud.add_balance_title") });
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
    createEl("form", { id: "oil-balance-form", novalidate: true }, [
      bodyEl,
      createEl("div", { className: "dialog-footer" }, [cancelBtn, saveBtn]),
    ])
  );
  const dialogEl = /** @type {HTMLDialogElement} */ (
    createEl("dialog", { id: "oil-balance-modal", "aria-labelledby": "oil-balance-modal-title" }, [
      createEl("div", { className: "dialog-header" }, [titleEl, closeBtn]),
      formEl,
    ])
  );
  dialogHost.appendChild(dialogEl);
  const teardown = setupDialog(dialogEl, { closeOnBackdrop: true });

  let dateInput = null;
  let heightInput = null;
  let litersInput = null;
  let notesInput = null;

  function showError(msg) {
    errorEl.textContent = msg || "";
    errorEl.hidden = !msg;
  }

    function renderFields(balance) {
    const lang = getLanguage();
    const lenCm = Number(tankDimensions?.lengthCm || 0);
    const widCm = Number(tankDimensions?.widthCm || 0);
    const hasDims = lenCm > 0 && widCm > 0;
    const cmToLitersFactor = hasDims ? (lenCm * widCm) / 1000 : 0;

    let initialLitersVal = "";
    if (balance?.liters != null) {
      initialLitersVal = formatDecimalDisplay(balance.liters, lang, { decimals: 2 });
    } else if (balance?.level_cm != null && hasDims) {
      initialLitersVal = formatDecimalDisplay(Number(balance.level_cm) * cmToLitersFactor, lang, { decimals: 2 });
    }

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
      value: initialLitersVal,
    });
    notesInput = createEl("input", {
      type: "text",
      id: "oil-b-notes",
      maxlength: "500",
      value: balance?.notes || "",
    });

    if (hasDims) {
      heightInput.addEventListener("input", () => {
        const parsedH = parseDecimalInput(heightInput.value.trim());
        if (parsedH === null) {
          litersInput.value = "";
          return;
        }
        const computedL = Number(parsedH) * cmToLitersFactor;
        litersInput.value = Number.isFinite(computedL) && computedL >= 0
          ? formatDecimalDisplay(computedL, lang, { decimals: 2 })
          : "";
      });
      litersInput.addEventListener("input", () => {
        const parsedL = parseDecimalInput(litersInput.value.trim());
        if (parsedL === null) {
          heightInput.value = "";
          return;
        }
        const computedH = Number(parsedL) / cmToLitersFactor;
        heightInput.value = Number.isFinite(computedH) && computedH >= 0
          ? formatDecimalDisplay(computedH, lang, { decimals: 1 })
          : "";
      });
    }

    const dimParts = [];
    if (lenCm > 0) dimParts.push(`${t("building.oil_length_label")}: ${formatDecimalDisplay(lenCm, lang, { decimals: 1 })} cm`);
    if (widCm > 0) dimParts.push(`${t("building.oil_width_label")}: ${formatDecimalDisplay(widCm, lang, { decimals: 1 })} cm`);

    const infoNodes = [
      createEl("p", { className: "text-xs text-secondary", text: t("oil_crud.balance_hint") }),
    ];
    if (dimParts.length > 0) {
      infoNodes.push(
        createEl("p", {
          className: "text-xs text-muted",
          text: dimParts.join(" · "),
        }),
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