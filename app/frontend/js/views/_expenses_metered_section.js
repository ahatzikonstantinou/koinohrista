/**
 * Koinohrista v2 — Submeter Controls & Preview Table for Expenses Form Modal.
 * Cohesive internal module imported by `./_expenses_modals.js` (unidirectional DAG).
 * Zero `data-guide-id` inside `<dialog>`.
 */

import { ApiError, fetchProfileSubmeters, previewMeteredExpense, withButtonLock } from "../core/api.js";
import { t } from "../core/i18n.js";
import { createEl, setChildren } from "../core/ui_primitives.js";
import { formatCurrency, parseDecimalInput } from "../utils.js";

function fieldGroup(labelText, control) {
  return createEl("label", { className: "field" }, [
    createEl("span", { className: "field-label", text: labelText }),
    control,
  ]);
}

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

export function renderMeteredPreviewTable(preview, aptNameByUuid, lang) {
  const currency = preview.currency || "EUR";
  const rows = (preview.lines || []).map((line) => {
    const aptLabel = aptNameByUuid.get(line.apartment_uuid) || line.apartment_uuid;
    const baseText = `${line.previous_reading} (${line.previous_reading_date})`;
    const currText = `${line.current_reading} ${line.unit || ""}`.trim();
    const deltaText = `${line.consumption_delta}`;
    const pctText = `${line.allocated_share_pct}%`;
    const amtText = formatCurrency(Number(line.allocated_amount), currency, lang);
    return createEl("tr", {}, [
      createEl("td", { "data-label": t("heating_oil_whatif.apartment_col"), text: `${aptLabel} (${line.meter_code})` }),
      createEl("td", { "data-label": t("finance_v2.submeter_initial_reading"), className: "num", text: baseText }),
      createEl("td", { "data-label": t("finance_v2.submeter_current_reading"), className: "num", text: currText }),
      createEl("td", { "data-label": t("finance_v2.submeter_consumption"), className: "num", text: deltaText }),
      createEl("td", { "data-label": t("heating_oil_whatif.share_pct_col"), className: "num", text: pctText }),
      createEl("td", { "data-label": t("heating_oil_whatif.total_share_col"), className: "num", text: amtText }),
    ]);
  });

  const table = createEl("table", { className: "data-table" }, [
    createEl("thead", {}, [
      createEl("tr", {}, [
        createEl("th", { text: t("heating_oil_whatif.apartment_col") }),
        createEl("th", { className: "num", text: t("finance_v2.submeter_initial_reading") }),
        createEl("th", { className: "num", text: t("finance_v2.submeter_current_reading") }),
        createEl("th", { className: "num", text: t("finance_v2.submeter_consumption") }),
        createEl("th", { className: "num", text: t("heating_oil_whatif.share_pct_col") }),
        createEl("th", { className: "num", text: t("heating_oil_whatif.total_share_col") }),
      ]),
    ]),
    createEl("tbody", {}, rows),
  ]);

  return createEl("div", { className: "stack" }, [
    createEl("div", { className: "cluster-between" }, [
      createEl("strong", { text: t("heating_oil_whatif.preview_title") }),
      createEl("span", {
        className: "badge badge-success",
        text: `${t("finance_v2.submeter_consumption")}: ${preview.total_delta} · ${formatCurrency(Number(preview.amount), currency, lang)}`,
      }),
    ]),
    createEl("div", { className: "table-responsive" }, [table]),
  ]);
}

export function createMeteredExpenseControls({
  buildingUuid, defaultDate, amountInput, profileSelect, errorBanner,
  aptNameByUuid, currency, lang, isMeteredMode,
}) {
  const meterBillTypeSelect = buildSelect([
    { value: "settlement", label: t("oil_settlement.status_settled") },
    { value: "estimate", label: t("oil_crud.estimated_value") },
  ], "settlement");
  const readingDateInput = createEl("input", { type: "date", className: "input", value: defaultDate });
  const periodStartInput = createEl("input", { type: "date", className: "input", value: "" });
  const periodEndInput = createEl("input", { type: "date", className: "input", value: "" });
  const meterInputsWrap = createEl("div", { className: "stack" });
  const meterPreviewWrap = createEl("div", { className: "stack", hidden: true });
  const previewBtn = createEl("button", { type: "button", className: "btn btn-secondary btn-sm", text: t("rent_backfill.preview") });

  const section = createEl("div", { className: "card stack", "data-section": "metered-expense", hidden: true }, [
    createEl("div", { className: "cluster-between" }, [
      createEl("strong", { text: t("finance_v2.submeter_label") }),
      previewBtn,
    ]),
    createEl("div", { className: "grid-auto" }, [
      fieldGroup(t("finance_v2.submeter_label"), meterBillTypeSelect),
      fieldGroup(t("oil_settlement.settlement_date_label"), readingDateInput),
      fieldGroup(t("period_filter.from"), periodStartInput),
      fieldGroup(t("period_filter.to"), periodEndInput),
    ]),
    createEl("span", { className: "field-label", text: t("finance_v2.submeter_members_label") }),
    meterInputsWrap,
    meterPreviewWrap,
  ]);

  let meterReadingInputs = new Map();
  let lastPreview = null;
  let meterLoadToken = 0;

  const invalidatePreview = () => {
    lastPreview = null;
    meterPreviewWrap.hidden = true;
    setChildren(meterPreviewWrap, []);
  };

  const collectMeterReadings = () => {
    const out = {};
    for (const [aptUuid, inputEl] of meterReadingInputs.entries()) {
      const val = parseDecimalInput(inputEl.value);
      if (val === null || Number(val) < 0) {
        return null;
      }
      out[aptUuid] = Number(val).toFixed(2);
    }
    return Object.keys(out).length > 0 ? out : null;
  };

  const loadSubmetersForProfile = async (profileUuid) => {
    const token = ++meterLoadToken;
    invalidatePreview();
    meterReadingInputs = new Map();
    setChildren(meterInputsWrap, []);
    if (!profileUuid || !isMeteredMode()) {
      return;
    }
    try {
      const meters = await fetchProfileSubmeters(buildingUuid, profileUuid);
      if (token !== meterLoadToken) {
        return;
      }
      const loaded = Array.isArray(meters) ? meters.filter((m) => m.is_active !== false) : [];
      const rows = loaded.map((m) => {
        const inputEl = createEl("input", {
          type: "text",
          inputmode: "decimal",
          className: "input num",
          "data-submeter-apt": m.apartment_uuid,
          placeholder: t("finance_v2.submeter_current_reading"),
        });
        inputEl.addEventListener("input", invalidatePreview);
        meterReadingInputs.set(m.apartment_uuid, inputEl);
        const aptLabel = aptNameByUuid.get(m.apartment_uuid) || m.apartment_uuid;
        return fieldGroup(`${aptLabel} · ${m.meter_label} (${m.unit_of_measure})`, inputEl);
      });
      setChildren(meterInputsWrap, rows.length ? [createEl("div", { className: "grid-auto" }, rows)] : [
        createEl("p", { className: "text-muted", text: t("finance_v2.error_missing_target") }),
      ]);
    } catch (err) {
      if (token === meterLoadToken) {
        errorBanner.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
        errorBanner.hidden = false;
      }
    }
  };

  previewBtn.addEventListener("click", async () => {
    errorBanner.hidden = true;
    const parsedAmount = parseDecimalInput(amountInput.value);
    if (parsedAmount === null || Number(parsedAmount) <= 0) {
      errorBanner.textContent = t("ingestion.error_total_invalid");
      errorBanner.hidden = false;
      return;
    }
    const readings = collectMeterReadings();
    if (!readings || !readingDateInput.value) {
      errorBanner.textContent = t("finance_v2.error_invalid_submeter_rollover");
      errorBanner.hidden = false;
      return;
    }
    await withButtonLock(previewBtn, async () => {
      try {
        const preview = await previewMeteredExpense({
          building_uuid: buildingUuid,
          allocation_profile_uuid: profileSelect.value,
          bill_type: meterBillTypeSelect.value,
          reading_date: readingDateInput.value,
          amount_base: Number(parsedAmount).toFixed(2),
          readings_by_apartment_uuid: readings,
          currency,
          period_start: periodStartInput.value || null,
          period_end: periodEndInput.value || null,
        });
        lastPreview = preview;
        setChildren(meterPreviewWrap, [renderMeteredPreviewTable(preview, aptNameByUuid, lang)]);
        meterPreviewWrap.hidden = false;
      } catch (err) {
        invalidatePreview();
        errorBanner.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
        errorBanner.hidden = false;
      }
    });
  });

  [amountInput, meterBillTypeSelect, readingDateInput, periodStartInput, periodEndInput].forEach((el) => {
    el.addEventListener("input", invalidatePreview);
    el.addEventListener("change", invalidatePreview);
  });

  return {
    section,
    meterBillTypeSelect,
    readingDateInput,
    periodStartInput,
    periodEndInput,
    invalidatePreview,
    collectMeterReadings,
    loadSubmetersForProfile,
    getLastPreview: () => lastPreview,
  };
}
