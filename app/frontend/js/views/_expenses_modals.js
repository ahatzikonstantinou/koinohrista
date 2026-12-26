/**
 * Koinohrista v2 — Expenses CRUD, Recurring & 1-to-N Split Modals (Vanilla ES6+).
 * Strict contract: zero `data-guide-id` inside `<dialog>`, `inputmode="decimal"`
 * with `parseDecimalInput`, and all text via `t()`.
 */

import {
  ApiError,
  createExpense,
  createRecurringExpenses,
  issueMeteredExpense,
  splitExpense,
  updateExpense,
  withButtonLock,
} from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";
import { formatCurrency, parseDecimalInput } from "../utils.js";
import { createMeteredExpenseControls } from "./_expenses_metered_section.js";

const CATEGORIES = [
  "general", "electricity", "water", "natural_gas", "heating", "elevator",
  "cleaning", "maintenance", "insurance", "management", "garbage", "internet", "other",
];
const PAYERS = ["tenant", "owner", "shared"];

function buildSelect(options, selectedValue) {
  const select = createEl("select", { className: "input" });
  for (const opt of options) {
    const optionEl = createEl("option", { value: opt.value, text: opt.label });
    if (String(opt.value) === String(selectedValue ?? "")) {
      optionEl.selected = true;
    }
    select.appendChild(optionEl);
  }
  return select;
}

function fieldGroup(labelText, control) {
  return createEl("label", { className: "field" }, [
    createEl("span", { className: "field-label", text: labelText }),
    control,
  ]);
}

function dialogHeader(titleText) {
  return createEl("div", { className: "dialog-header" }, [
    createEl("h2", { className: "dialog-title", text: titleText }),
    createEl("button", {
      type: "button",
      className: "btn btn-ghost",
      "data-dialog-close": true,
      "aria-label": t("actions.close"),
      text: "×",
    }),
  ]);
}

function toCents(raw) {
  const parsed = parseDecimalInput(raw);
  return parsed !== null && Number.isFinite(Number(parsed)) && Number(parsed) > 0 ? Math.round(Number(parsed) * 100) : null;
}

export function openExpenseFormDialog({
  dialogHost, buildingUuid, year, month, item = null,
  allocationProfiles = [], apartments = [], canWriteBuilding = false, onSaved,
}) {
  const isEdit = Boolean(item);
  const lang = getLanguage();
  const dialog = createEl("dialog", { className: "dialog" });
  const errorBanner = createEl("div", { className: "alert alert-danger", hidden: true });
  const aptNameByUuid = new Map(apartments.map((a) => [a.public_uuid, a.name]));
  const profileByUuid = new Map(allocationProfiles.map((p) => [p.public_uuid, p]));

  const titleInput = createEl("input", {
    type: "text", className: "input", value: item?.title || "", required: true, maxlength: "200",
  });
  const categorySelect = buildSelect(
    CATEGORIES.map((c) => ({ value: c, label: t(`ingestion.category_${c}`) })),
    item?.category || "general",
  );
  const amountInput = createEl("input", {
    type: "text", inputmode: "decimal", className: "input num",
    value: item ? String(item.amount_base ?? "") : "",
    placeholder: t("ingestion.total_amount_placeholder"), required: true,
  });
  const payerSelect = buildSelect(
    PAYERS.map((p) => ({ value: p, label: t(`ingestion.payer_${p}`) })),
    item?.payer_responsibility || "tenant",
  );

  const aptOptions = [];
  if (canWriteBuilding || (isEdit && item?.collection_mode === "common_charges")) {
    aptOptions.push({ value: "", label: t("expenses.filter_common") });
  }
  for (const apt of apartments) {
    if (canWriteBuilding || apt.can_write || item?.apartment_uuid === apt.public_uuid) {
      aptOptions.push({ value: apt.public_uuid, label: apt.name });
    }
  }
  const apartmentSelect = buildSelect(aptOptions, item?.apartment_uuid || "");
  const profileSelect = buildSelect(
    [{ value: "", label: t("ingestion.profile_default_auto") }, ...allocationProfiles.map((p) => ({ value: p.public_uuid, label: p.name }))],
    item?.allocation_profile_uuid || "",
  );
  const profileField = fieldGroup(t("expenses.field_allocation_profile"), profileSelect);

  const initialInclude = item
    ? item.collection_mode === "common_charges"
    : true;
  const includeCheck = createEl("input", { type: "checkbox", checked: initialInclude });
  const isFutureCheck = createEl("input", { type: "checkbox", checked: item ? Boolean(item.is_future) : false });
  const defaultDate = `${year}-${String(month).padStart(2, "0")}-01`;
  const billDateInput = createEl("input", {
    type: "date", className: "input", value: item?.bill_date || defaultDate,
  });
  const billDateField = fieldGroup(t("expenses.field_bill_date"), billDateInput);
  const reminderInput = createEl("input", { type: "date", className: "input", value: item?.reminder_start_date || "" });
  const reminderField = fieldGroup(t("expenses.field_reminder_start"), reminderInput);
  const paidDateInput = createEl("input", { type: "date", className: "input", value: item?.provider_paid_date || "" });

  const isMeteredMode = () => {
    if (isEdit || apartmentSelect.value) {
      return false;
    }
    const prof = profileByUuid.get(profileSelect.value);
    return prof?.allocation_method === "submeter";
  };

  const metered = createMeteredExpenseControls({
    buildingUuid,
    defaultDate,
    amountInput,
    profileSelect,
    errorBanner,
    aptNameByUuid,
    currency: item?.base_currency || "EUR",
    lang,
    isMeteredMode,
  });
  const {
    section: meteredSection,
    meterBillTypeSelect,
    readingDateInput,
    periodStartInput,
    periodEndInput,
    invalidatePreview,
    collectMeterReadings,
    loadSubmetersForProfile,
    getLastPreview,
  } = metered;

  const isRecurringCheck = createEl("input", { type: "checkbox" });
  const nextMonth = month === 12 ? 1 : month + 1;
  const nextYear = month === 12 ? year + 1 : year;
  const intervalInput = createEl("input", { type: "text", inputmode: "numeric", className: "input num", value: "1" });
  const endYearInput = createEl("input", { type: "text", inputmode: "numeric", className: "input num", value: String(nextYear) });
  const endMonthInput = createEl("input", { type: "text", inputmode: "numeric", className: "input num", value: String(nextMonth) });
  const recurringFieldsWrap = createEl("div", { className: "grid-auto", hidden: true }, [
    fieldGroup(t("expenses.field_interval_months"), intervalInput),
    fieldGroup(t("expenses.field_end_year"), endYearInput),
    fieldGroup(t("expenses.field_end_month"), endMonthInput),
  ]);

  const syncVisibility = () => {
    const isSpecific = Boolean(apartmentSelect.value);
    profileField.hidden = isSpecific;
    if (isSpecific && !isEdit) {
      includeCheck.checked = false;
    }
    const metered = isMeteredMode();
    meteredSection.hidden = !metered;
    const isFuture = isFutureCheck.checked;
    billDateField.hidden = isFuture;
    reminderField.hidden = !isFuture;
    if (!isEdit) {
      recurringFieldsWrap.hidden = metered || !isRecurringCheck.checked;
    }
  };
  apartmentSelect.addEventListener("change", () => {
    invalidatePreview();
    syncVisibility();
  });
  profileSelect.addEventListener("change", () => {
    const prof = profileByUuid.get(profileSelect.value);
    if (!isEdit && prof?.default_collection_mode) {
      includeCheck.checked = prof.default_collection_mode === "common_charges";
    }
    syncVisibility();
    if (isMeteredMode()) {
      loadSubmetersForProfile(profileSelect.value);
    } else {
      invalidatePreview();
    }
  });
  isFutureCheck.addEventListener("change", syncVisibility);
  isRecurringCheck.addEventListener("change", syncVisibility);
  syncVisibility();
  if (isMeteredMode()) {
    loadSubmetersForProfile(profileSelect.value);
  }

  const submitBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("actions.save") });
  const formBody = [
    errorBanner,
    fieldGroup(t("expenses.field_title"), titleInput),
    createEl("div", { className: "grid-auto" }, [
      fieldGroup(t("expenses.field_category"), categorySelect),
      fieldGroup(t("expenses.field_amount"), amountInput),
      fieldGroup(t("expenses.field_payer_responsibility"), payerSelect),
    ]),
    createEl("div", { className: "grid-auto" }, [
      fieldGroup(t("expenses.field_apartment"), apartmentSelect),
      profileField,
    ]),
    meteredSection,
    createEl("label", { className: "cluster" }, [includeCheck, createEl("span", { text: t("expenses.field_include_in_sheet") })]),
    createEl("label", { className: "cluster" }, [isFutureCheck, createEl("span", { text: t("expenses.field_is_future") })]),
    createEl("div", { className: "grid-auto" }, [
      billDateField,
      reminderField,
      fieldGroup(t("expenses.field_provider_paid_date"), paidDateInput),
    ]),
  ];
  if (!isEdit) {
    formBody.push(
      createEl("label", { className: "cluster" }, [isRecurringCheck, createEl("span", { text: t("expenses.field_is_recurring") })]),
      recurringFieldsWrap,
    );
  }

  const form = createEl("form", { className: "stack" }, [
    ...formBody,
    createEl("div", { className: "dialog-footer" }, [
      createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") }),
      submitBtn,
    ]),
  ]);

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    errorBanner.hidden = true;
    const parsedAmount = parseDecimalInput(amountInput.value);
    if (!titleInput.value.trim()) {
      errorBanner.textContent = t("ingestion.error_line_title_required", { num: 1 });
      errorBanner.hidden = false;
      return;
    }
    if (parsedAmount === null || parsedAmount <= 0) {
      errorBanner.textContent = t("ingestion.error_total_invalid");
      errorBanner.hidden = false;
      return;
    }
    if (isMeteredMode()) {
      const readings = collectMeterReadings();
      if (!readings || !readingDateInput.value) {
        errorBanner.textContent = t("finance_v2.error_invalid_submeter_rollover");
        errorBanner.hidden = false;
        return;
      }
      await withButtonLock(submitBtn, async () => {
        try {
          await issueMeteredExpense({
            building_uuid: buildingUuid,
            allocation_profile_uuid: profileSelect.value,
            title: titleInput.value.trim(),
            billing_year: year,
            billing_month: month,
            amount_base: parsedAmount.toFixed(2),
            reading_bill_type: meterBillTypeSelect.value,
            reading_date: readingDateInput.value,
            readings_by_apartment_uuid: readings,
            currency: item?.base_currency || "EUR",
            payer_responsibility: payerSelect.value,
            period_start: periodStartInput.value || null,
            period_end: periodEndInput.value || null,
            preview_fingerprint: getLastPreview()?.preview_fingerprint || null,
          });
          showToast(t("expenses.saved_toast"), { variant: "success" });
          closeDialog(dialog, "saved");
          onSaved?.();
        } catch (err) {
          errorBanner.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
          errorBanner.hidden = false;
        }
      });
      return;
    }

    const aptUuid = apartmentSelect.value || null;
    const isFuture = isFutureCheck.checked;
    const sharedPayload = {
      title: titleInput.value.trim(),
      category: categorySelect.value,
      amount_base: parsedAmount.toFixed(2),
      payer_responsibility: payerSelect.value,
      collection_mode: includeCheck.checked ? "common_charges" : "standalone",
      apartment_uuid: aptUuid,
      allocation_profile_uuid: aptUuid ? null : profileSelect.value || null,
      bill_date: isFuture ? null : billDateInput.value || null,
      reminder_start_date: isFuture ? reminderInput.value || null : null,
      provider_paid_date: paidDateInput.value || null,
    };

    await withButtonLock(submitBtn, async () => {
      try {
        if (isEdit) {
          await updateExpense(item.public_uuid, sharedPayload);
          showToast(t("expenses.saved_toast"), { variant: "success" });
        } else {
          const created = await createExpense({
            ...sharedPayload, building_uuid: buildingUuid, billing_year: year, billing_month: month,
          });
          if (isRecurringCheck.checked) {
            const generated = await createRecurringExpenses({
              source_expense_uuid: created.public_uuid,
              interval_months: Math.max(1, Math.min(12, Number.parseInt(intervalInput.value, 10) || 1)),
              end_year: Number.parseInt(endYearInput.value, 10) || nextYear,
              end_month: Math.max(1, Math.min(12, Number.parseInt(endMonthInput.value, 10) || nextMonth)),
            });
            showToast(t("expenses.recurring_saved_toast", { count: 1 + (Array.isArray(generated) ? generated.length : 0) }), { variant: "success" });
          } else {
            showToast(t("expenses.saved_toast"), { variant: "success" });
          }
        }
        closeDialog(dialog, "saved");
        onSaved?.();
      } catch (err) {
        errorBanner.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
        errorBanner.hidden = false;
      }
    });
  });

  setChildren(dialog, [
    dialogHeader(isEdit ? t("expenses.modal_edit_title") : t("expenses.modal_create_title")),
    createEl("div", { className: "dialog-body" }, [form]),
  ]);
  setChildren(dialogHost, [dialog]);
  setupDialog(dialog, { onClose: () => dialog.remove() });
  openDialog(dialog);
}

export function openExpenseSplitDialog({ dialogHost, item, allocationProfiles = [], apartments = [], onSaved }) {
  const lang = getLanguage();
  const currency = item.base_currency || "EUR";
  const targetCents = toCents(item.amount_base) || 0;
  const dialog = createEl("dialog", { className: "dialog" });
  const errorBanner = createEl("div", { className: "alert alert-danger", hidden: true });
  const linesWrap = createEl("div", { className: "stack" });
  const sumStatusEl = createEl("div", { className: "badge" });
  const isSpecific = Boolean(item.apartment_uuid) || item.silo === "ownership" || item.collection_mode === "standalone";
  const lineRows = [];

  const updateSumDisplay = () => {
    let sumCents = 0;
    let allValid = true;
    for (const row of lineRows) {
      const c = toCents(row.amountInput.value);
      if (c === null) {
        allValid = false;
      } else {
        sumCents += c;
      }
    }
    const balanced = allValid && sumCents === targetCents;
    sumStatusEl.className = balanced ? "badge badge-success" : "badge badge-warning";
    sumStatusEl.textContent = `${t("expenses.split_total_label")}: ${formatCurrency(sumCents / 100, currency, lang)} / ${t("expenses.split_target_label")}: ${formatCurrency(targetCents / 100, currency, lang)}`;
    return balanced;
  };

  const renderLines = () => {
    setChildren(
      linesWrap,
      lineRows.map((row, idx) =>
        createEl("div", { className: "card stack" }, [
          createEl("div", { className: "cluster-between" }, [
            createEl("strong", { text: t("ingestion.line_number_label", { num: idx + 1 }) }),
            createEl("button", {
              type: "button", className: "btn btn-ghost btn-sm", text: t("ingestion.remove_split_line"),
              disabled: lineRows.length <= 2,
              onClick: () => {
                if (lineRows.length > 2) {
                  lineRows.splice(idx, 1);
                  renderLines();
                  updateSumDisplay();
                }
              },
            }),
          ]),
          createEl("div", { className: "grid-auto" }, [
            fieldGroup(t("expenses.field_title"), row.titleInput),
            fieldGroup(t("expenses.field_amount"), row.amountInput),
          ]),
          createEl("div", { className: "grid-auto" }, [
            fieldGroup(t("expenses.field_category"), row.categorySelect),
            fieldGroup(t("expenses.field_payer_responsibility"), row.payerSelect),
            fieldGroup(isSpecific ? t("expenses.field_apartment") : t("expenses.field_allocation_profile"), row.targetSelect),
          ]),
        ]),
      ),
    );
  };

  const addLine = (initialAmount = "") => {
    const titleInput = createEl("input", { type: "text", className: "input", value: item.title, required: true });
    const amountInput = createEl("input", { type: "text", inputmode: "decimal", className: "input num", value: initialAmount, required: true });
    amountInput.addEventListener("input", updateSumDisplay);
    const categorySelect = buildSelect(CATEGORIES.map((c) => ({ value: c, label: t(`ingestion.category_${c}`) })), item.category || "general");
    const payerSelect = buildSelect(PAYERS.map((p) => ({ value: p, label: t(`ingestion.payer_${p}`) })), item.payer_responsibility || "tenant");
    const targetOptions = isSpecific
      ? apartments.map((a) => ({ value: a.public_uuid, label: a.name }))
      : [{ value: "", label: t("ingestion.profile_default_auto") }, ...allocationProfiles.map((p) => ({ value: p.public_uuid, label: p.name }))];
    const targetSelect = buildSelect(targetOptions, isSpecific ? item.apartment_uuid || "" : item.allocation_profile_uuid || "");
    lineRows.push({ titleInput, amountInput, categorySelect, payerSelect, targetSelect });
  };

  const halfCents = Math.floor(targetCents / 2);
  addLine((halfCents / 100).toFixed(2));
  addLine(((targetCents - halfCents) / 100).toFixed(2));
  renderLines();
  updateSumDisplay();

  const submitBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("expenses.split_submit") });
  const form = createEl("form", { className: "stack" }, [
    errorBanner,
    sumStatusEl,
    linesWrap,
    createEl("div", { className: "cluster-between" }, [
      createEl("button", {
        type: "button", className: "btn btn-secondary", text: t("expenses.split_add_line"),
        onClick: () => { addLine(""); renderLines(); updateSumDisplay(); },
      }),
      createEl("div", { className: "cluster" }, [
        createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") }),
        submitBtn,
      ]),
    ]),
  ]);

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    errorBanner.hidden = true;
    if (!updateSumDisplay()) {
      errorBanner.textContent = t("ingestion.error_sum_mismatch", {
        sum: sumStatusEl.textContent, total: formatCurrency(targetCents / 100, currency, lang),
      });
      errorBanner.hidden = false;
      return;
    }
    const linesPayload = lineRows.map((row) => ({
      title: row.titleInput.value.trim(),
      amount_base: parseDecimalInput(row.amountInput.value).toFixed(2),
      category: row.categorySelect.value,
      payer_responsibility: row.payerSelect.value,
      apartment_uuid: isSpecific ? row.targetSelect.value || item.apartment_uuid : null,
      allocation_profile_uuid: isSpecific ? null : row.targetSelect.value || null,
    }));

    await withButtonLock(submitBtn, async () => {
      try {
        await splitExpense(item.public_uuid, { lines: linesPayload });
        showToast(t("expenses.split_saved_toast"), { variant: "success" });
        closeDialog(dialog, "split");
        onSaved?.();
      } catch (err) {
        errorBanner.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
        errorBanner.hidden = false;
      }
    });
  });

  setChildren(dialog, [
    dialogHeader(t("expenses.split_modal_title")),
    createEl("div", { className: "dialog-body" }, [form]),
  ]);
  setChildren(dialogHost, [dialog]);
  setupDialog(dialog, { onClose: () => dialog.remove() });
  openDialog(dialog);
}
