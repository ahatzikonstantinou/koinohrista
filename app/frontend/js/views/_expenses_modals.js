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
import { closeDialog, createEl, makeFieldHelp, openDialog, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";
import { formatCurrency, parseDecimalInput } from "../utils.js";
import { createManualExpenseFields } from "./_expenses_manual_fields.js";
import { createMeteredExpenseControls } from "./_expenses_metered_section.js";
import { collectionModeLabel, DEFAULT_COLLECTION_MODES } from "./_building_profiles_helpers.js";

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
  dialogHost, buildingUuid, year, month, item = null, currency = item?.base_currency || "EUR",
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
  const amountInput = createEl("input", {
    type: "text", inputmode: "decimal", className: "input num", "data-currency": currency,
    value: item ? String(item.amount_base ?? "") : "",
    placeholder: t("ingestion.total_amount_placeholder"), required: true,
  });
  const payerSelect = buildSelect(
    PAYERS.map((p) => ({ value: p, label: t(`ingestion.payer_${p}`) })),
    item?.payer_responsibility || "tenant",
  );

  const buildingExpense = isEdit ? item.silo !== "ownership" : canWriteBuilding;
  const modeSelect = buildSelect(
    DEFAULT_COLLECTION_MODES.map((value) => ({ value, label: collectionModeLabel(value) })),
    item?.collection_mode || (buildingExpense ? "common_charges" : "standalone"),
  );
  modeSelect.name = "collection_mode";
  modeSelect.disabled = !buildingExpense || (isEdit && item.status !== "draft");
  const apartmentSelect = buildSelect([
    ...(buildingExpense ? [{ value: "", label: t("expenses.field_allocation_profile") }] : []),
    ...(buildingExpense && (apartments.length > 1 || item?.manual_amounts)
      ? [{ value: "manual", label: t("expenses.manual_allocation") }] : []),
    ...apartments.filter((a) => buildingExpense || a.can_write || a.public_uuid === item?.apartment_uuid)
      .map((a) => ({ value: a.public_uuid, label: a.name })),
  ], item?.manual_amounts ? "manual" : item?.apartment_uuid);
  apartmentSelect.name = "apartment_uuid";
  apartmentSelect.disabled = isEdit && !buildingExpense;
  apartmentSelect.required = !buildingExpense;
  const apartmentField = fieldGroup(t("expenses.field_charge_target"), apartmentSelect);
  const profileSelect = buildSelect(
    [{ value: "", label: t("ingestion.profile_default_auto") }, ...allocationProfiles.map((p) => ({ value: p.public_uuid, label: p.name }))],
    item?.allocation_profile_uuid || "",
  );
  profileSelect.name = "allocation_profile_uuid";
  const profileField = fieldGroup(t("expenses.field_allocation_profile"), profileSelect);

  const defaultDate = `${year}-${String(month).padStart(2, "0")}-01`;
  const billDateInput = createEl("input", {
    type: "date", name: "bill_date", className: "input", value: isEdit ? item.bill_date || "" : defaultDate,
    required: isEdit && item.status === "issued" && Boolean(item.bill_date),
  });
  const billDateField = fieldGroup(t("expenses.field_bill_date"), billDateInput);
  const billDateHint = createEl("small", { className: "text-muted" });
  billDateField.append(billDateHint);
  const reminderInput = createEl("input", { type: "date", className: "input", value: item?.reminder_start_date || "" });
  const reminderField = fieldGroup(t("expenses.field_reminder_start"), reminderInput);
  const paidDateInput = createEl("input", { type: "date", className: "input", value: item?.provider_paid_date || "" });

  const isManual = () => modeSelect.value === "standalone" && apartmentSelect.value === "manual";
  const targetApartment = () => modeSelect.value === "standalone" && !isManual() ? apartmentSelect.value || null : null;
  const isMeteredMode = () => !isEdit && !targetApartment() && !isManual()
    && profileByUuid.get(profileSelect.value)?.allocation_method === "submeter";

  const manualAllocation = createManualExpenseFields({
    apartments, currency, initialAmounts: item?.manual_amounts, buildSelect, fieldGroup,
  });

  const metered = createMeteredExpenseControls({
    buildingUuid,
    defaultDate,
    amountInput,
    profileSelect,
    errorBanner,
    aptNameByUuid,
    currency,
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

  const recurringToggle = createEl("div", { className: "cluster" }, [
    createEl("label", { className: "cluster" }, [
      isRecurringCheck, createEl("span", { text: t("expenses.field_is_recurring") }),
    ]),
    ...makeFieldHelp("expense-recurring-help", t("expenses.field_is_recurring"), [
      t("expenses.recurring_help_schedule"), t("expenses.recurring_help_drafts"), t("expenses.recurring_help_changes"),
    ]),
  ]);
  const dates = createEl("div", { className: "grid-auto" }, [
    billDateField, reminderField, fieldGroup(t("expenses.field_provider_paid_date"), paidDateInput),
  ]);
  const syncDates = () => {
    reminderField.hidden = Boolean(billDateInput.value);
    billDateHint.textContent = billDateInput.required
      ? t("expenses.issued_date_hint") : t("expenses.bill_date_hint");
    if (item?.status === "draft" && billDateInput.value) {
      billDateHint.textContent += " " + t("expenses.issue_draft_hint");
    }
  };
  const syncRecurring = () => { recurringFieldsWrap.hidden = isMeteredMode() || !isRecurringCheck.checked; };
  const syncTarget = () => {
    const standalone = modeSelect.value === "standalone";
    apartmentField.hidden = !standalone;
    profileField.hidden = Boolean(targetApartment()) || isManual();
    profileSelect.required = standalone && !profileField.hidden;
    profileSelect.options[0].textContent = t(standalone ? "expenses.choose_profile" : "ingestion.profile_default_auto");
    const metered = isMeteredMode();
    manualAllocation.setActive(isManual());
    meteredSection.hidden = !metered;
    dates.hidden = recurringToggle.hidden = metered;
    syncRecurring();
    if (metered) loadSubmetersForProfile(profileSelect.value);
    else invalidatePreview();
  };
  for (const control of [modeSelect, apartmentSelect, profileSelect]) control.addEventListener("change", syncTarget);
  billDateInput.addEventListener("input", syncDates);
  billDateInput.addEventListener("change", syncDates);
  isRecurringCheck.addEventListener("change", syncRecurring);
  syncDates();
  syncTarget();

  const submitBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("actions.save") });
  const formBody = [
    errorBanner,
    fieldGroup(t("expenses.field_title"), titleInput),
    createEl("div", { className: "grid-auto" }, [
      fieldGroup(t("expenses.field_amount"), amountInput),
      fieldGroup(t("expenses.field_payer_responsibility"), payerSelect),
    ]),
    createEl("div", { className: "grid-auto" }, [
      fieldGroup(t("expenses.collection_mode"), modeSelect),
      apartmentField,
      profileField,
    ]),
    manualAllocation.section,
    meteredSection,
    dates,
  ];
  if (!isEdit) {
    formBody.push(recurringToggle, recurringFieldsWrap);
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
            amount_base: parsedAmount,
            reading_bill_type: meterBillTypeSelect.value,
            reading_date: readingDateInput.value,
            readings_by_apartment_uuid: readings,
            currency, collection_mode: modeSelect.value,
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

    const aptUuid = targetApartment();
    const manualAmounts = isManual() ? manualAllocation.read() : null;
    if (isManual() && !manualAmounts) {
      errorBanner.textContent = t("expenses.manual_allocation_invalid");
      errorBanner.hidden = false;
      return;
    }
    const sharedPayload = {
      title: titleInput.value.trim(),
      amount_base: parsedAmount,
      payer_responsibility: payerSelect.value,
      collection_mode: modeSelect.value,
      apartment_uuid: aptUuid,
      allocation_profile_uuid: aptUuid || isManual() ? null : profileSelect.value || null,
      ...(isManual() || item?.manual_amounts ? { manual_amounts: manualAmounts } : {}),
      bill_date: billDateInput.value || null,
      reminder_start_date: billDateInput.value ? null : reminderInput.value || null,
      provider_paid_date: paidDateInput.value || null,
    };

    await withButtonLock(submitBtn, async () => {
      try {
        if (isEdit) {
          await updateExpense(item.public_uuid, sharedPayload);
          showToast(t("expenses.saved_toast"), { variant: "success" });
        } else {
          const created = await createExpense({
            ...sharedPayload, building_uuid: buildingUuid, billing_year: year, billing_month: month, currency,
            silo: buildingExpense ? "building" : "ownership",
            status: sharedPayload.bill_date ? "issued" : "draft",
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
  const isSpecific = Boolean(item.apartment_uuid);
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
            fieldGroup(t("expenses.field_payer_responsibility"), row.payerSelect),
            fieldGroup(isSpecific ? t("expenses.field_apartment") : t("expenses.field_allocation_profile"), row.targetSelect),
          ]),
        ]),
      ),
    );
  };

  const addLine = (initialAmount = "") => {
    const titleInput = createEl("input", { type: "text", className: "input", value: item.title, required: true });
    const amountInput = createEl("input", { type: "text", inputmode: "decimal", "data-currency": currency, className: "input num", value: initialAmount, required: true });
    amountInput.addEventListener("input", updateSumDisplay);
    const payerSelect = buildSelect(PAYERS.map((p) => ({ value: p, label: t(`ingestion.payer_${p}`) })), item.payer_responsibility || "tenant");
    const targetOptions = isSpecific
      ? apartments.map((a) => ({ value: a.public_uuid, label: a.name }))
      : [{ value: "", label: t("ingestion.profile_default_auto") }, ...allocationProfiles.map((p) => ({ value: p.public_uuid, label: p.name }))];
    const targetSelect = buildSelect(targetOptions, isSpecific ? item.apartment_uuid || "" : item.allocation_profile_uuid || "");
    targetSelect.required = item.collection_mode === "standalone";
    targetSelect.disabled = item.silo === "ownership";
    lineRows.push({ titleInput, amountInput, payerSelect, targetSelect });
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
      amount_base: parseDecimalInput(row.amountInput.value),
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
