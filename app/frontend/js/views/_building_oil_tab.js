import { ApiError, previewHeatingOilWhatIf, withButtonLock } from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import { createEl, renderSkeleton, setChildren } from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay, parseDecimalInput } from "../utils.js";
import { createBalanceModalController, createPurchaseModalController } from "./_building_oil_modals.js";
import { createCalcIconSvg } from "./_building_oil_modal_fields.js";
import { buildBalancesTable, buildOilSettlementHistory, buildPurchasesTable } from "./_building_oil_tables.js";
import { createOilSettlementDialog } from "./_oil_settlement_dialog.js";
import {
  FIELD_BY_KEY,
  FIELD_SPECS,
  formatFieldForInput,
  renderIdleOilPreview,
  renderOilOutputs,
  renderOilWhatIfPreview,
} from "./_heating_oil_renderers.js";

/**
 * Render the Heating Oil tab inside `host`:
 * - `calculator`: What-If calculator + Apartment Distribution Preview
 * - `purchases`: Oil Purchases history + Add/Edit/Delete
 * - `balances`: Tank Measurements history + Add
 * - `settlements`: financial settlement history
 */
export function renderOilTab({
  host,
  detail,
  state,
  canEdit,
  dialogHost,
  activeSubTab = "calculator",
  onSubTabChange = null,
  onRefresh,
}) {
  const lang = getLanguage();
  const currency = detail.base_currency || state.baseCurrency || "EUR";
  const oil = detail.oil || { summary: null, purchases: [], balances: [] };
  const currentSubTab = ["calculator", "purchases", "balances", "settlements"].includes(activeSubTab)
    ? activeSubTab : "calculator";
  const settlementDialog = canEdit ? createOilSettlementDialog({ dialogHost, onSaved: onRefresh }) : null;

  const tankDimensions = {
    lengthCm: detail.oil_tank_length_cm,
    widthCm: detail.oil_tank_width_cm,
  };
  const purchaseModal = canEdit
    ? createPurchaseModalController({ dialogHost, buildingUuid: detail.building_uuid, tankDimensions, onSaved: onRefresh })
    : null;
  const balanceModal = canEdit
    ? createBalanceModalController({
      dialogHost,
      buildingUuid: detail.building_uuid,
      tankDimensions,
      onSaved: onRefresh,
    })
    : null;

  const latestBalanceDate = (oil.balances || []).reduce((max, b) => {
    const d = b?.measured_at ? String(b.measured_at).slice(0, 10) : "";
    return d > max ? d : max;
  }, "");
  const latestPurchaseDate = (oil.purchases || []).reduce((max, p) => {
    const d = p?.purchase_date ? String(p.purchase_date).slice(0, 10) : "";
    return d > max ? d : max;
  }, "");
  let latestCalcText = "—";
  if (latestBalanceDate && (!latestPurchaseDate || latestBalanceDate >= latestPurchaseDate)) {
    latestCalcText = `${latestBalanceDate} (${t("oil_crud.measurement_date")})`;
  } else if (latestPurchaseDate) {
    latestCalcText = `${latestPurchaseDate} (${t("oil_crud.purchase_date")})`;
  }

  const summary = oil.summary;
  const kpiCards = summary
    ? createEl("section", { className: "summary-metrics", "data-guide-id": "building-oil-summary" }, [
      createEl("div", { className: "summary-metric" }, [
        createEl("span", { className: "text-xs text-secondary", text: t("oil_crud.current_stock") }),
        createEl("strong", {
          className: "num",
          text: t("units.liters_unit", {
            liters: formatDecimalDisplay(summary.remaining_liters, lang, { decimals: 2 }),
          }),
        }),
      ]),
      createEl("div", { className: "summary-metric" }, [
        createEl("span", { className: "text-xs text-secondary", text: t("oil_crud.estimated_value") }),
        createEl("strong", { className: "num", text: formatCurrency(summary.estimated_value, currency, lang) }),
      ]),
      createEl("div", { className: "summary-metric" }, [
        createEl("span", { className: "text-xs text-secondary", text: t("oil_crud.last_calculated_date") }),
        createEl("strong", {
          className: "num",
          text: latestCalcText,
        }),
      ]),
    ])
    : null;

  const calcState = { values: { liters: "", unit_price: "", total_cost: "" }, computedField: null };
  const inputRefs = {};
  const outputsHost = createEl("div", { className: "summary-metrics" });
  const previewHost = createEl("section", { className: "card stack", "data-guide-id": "heating-oil-preview" });
  const calcErrorEl = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const clearBtn = createEl("button", {
    type: "button",
    className: "btn btn-secondary",
    text: t("heating_oil_whatif.clear_inputs"),
  });
  const calcBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("heating_oil_whatif.title") });
  const profiles = Array.isArray(detail.allocation_profiles) ? detail.allocation_profiles : [];
  const defaultProfile = profiles.find((profile) => profile.is_default) || profiles[0] || null;
  let selectedProfileUuid = defaultProfile?.public_uuid || "";
  let requestSequence = 0;
  let activePreviewController = null;

  const profileSelect = /** @type {HTMLSelectElement} */ (
    createEl(
      "select",
      {
        id: "oil-allocation-profile",
        onChange: () => {
          selectedProfileUuid = profileSelect.value;
        },
      },
      profiles.map((profile) =>
        createEl("option", {
          value: profile.public_uuid,
          selected: profile.public_uuid === selectedProfileUuid,
          text: profile.name,
        }),
      ),
    )
  );
  const profileField = createEl("div", { className: "field" }, [
    createEl("label", { for: "oil-allocation-profile", text: t("profiles.tab_title") }),
    profileSelect,
  ]);
  const fieldsGrid = createEl(
    "div",
    { className: "oil-form-grid" },
    FIELD_SPECS.map((spec) => {
      const inputEl = /** @type {HTMLInputElement} */ (
        createEl("input", {
          type: "text",
          id: spec.inputId,
          inputmode: "decimal",
          placeholder: t(spec.placeholderKey),
          "data-guide-id": spec.guideId,
          ...(spec.key !== "liters" ? { "data-currency-decimals": String(spec.decimals) } : {}),
          onInput: () => {
            calcState.values[spec.key] = inputEl.value;
            calcState.computedField = null;
          },
        })
      );
      inputRefs[spec.key] = inputEl;
      const calcLabel = t("heating_oil_whatif.calculate_field", { field: t(spec.labelKey) });
      const fieldCalcBtn = createEl(
        "button",
        {
          type: "button",
          className: "btn btn-secondary btn-icon oil-calc-field-btn",
          "data-calc-field": spec.key,
          "aria-label": calcLabel,
          title: calcLabel,
          onClick: () => {
            void calculateField(spec.key, fieldCalcBtn);
          },
        },
        [createCalcIconSvg()],
      );
      return createEl("div", { className: "field", style: { marginBlockEnd: "0" } }, [
        createEl("label", { for: spec.inputId, text: t(spec.labelKey) }),
        createEl("div", { className: "oil-input-row" }, [inputEl, fieldCalcBtn]),
      ]);
    }),
  );
  const calcForm = createEl("form", { className: "stack", novalidate: true }, [
    profileField,
    fieldsGrid,
    calcErrorEl,
    createEl("div", { className: "cluster", style: { justifyContent: "flex-end" } }, [clearBtn, calcBtn]),
    outputsHost,
  ]);

  function parseCalculatorValues() {
    const parsed = {
      liters: parseDecimalInput(calcState.values.liters),
      unit_price: parseDecimalInput(calcState.values.unit_price),
      total_cost: parseDecimalInput(calcState.values.total_cost),
    };
    const validKeys = Object.entries(parsed)
      .filter(([, value]) => value !== null && Number(value) > 0)
      .map(([key]) => key);
    const invalidKeys = Object.entries(calcState.values)
      .filter(([, rawValue]) => String(rawValue).trim() !== "")
      .filter(([key]) => parsed[key] === null || Number(parsed[key]) <= 0)
      .map(([key]) => key);
    return { parsed, validKeys, invalidKeys };
  }

  function buildPayload(parsed, targetKey = null) {
    const allKeys = ["liters", "unit_price", "total_cost"];
    let keepKeys;
    if (targetKey) {
      keepKeys = allKeys.filter((k) => k !== targetKey);
    } else {
      const valid = allKeys.filter((k) => parsed[k] !== null && Number(parsed[k]) > 0);
      if (valid.length >= 3) {
        const omitKey = calcState.computedField && allKeys.includes(calcState.computedField)
          ? calcState.computedField
          : "total_cost";
        keepKeys = allKeys.filter((k) => k !== omitKey);
      } else {
        keepKeys = valid;
      }
    }
    return {
      building_uuid: detail.building_uuid,
      year: state.year,
      month: state.month,
      liters: keepKeys.includes("liters") ? parsed.liters : null,
      unit_price: keepKeys.includes("unit_price") ? parsed.unit_price : null,
      total_cost: keepKeys.includes("total_cost") ? parsed.total_cost : null,
      allocation_profile_uuid: selectedProfileUuid || null,
    };
  }

  async function executeWhatIfPreview(payload, triggerBtn) {
    const seq = ++requestSequence;
    activePreviewController?.abort();
    const controller = new AbortController();
    activePreviewController = controller;
    await withButtonLock(triggerBtn, async () => {
      renderSkeleton(previewHost, 2, "card");
      try {
        const res = await previewHeatingOilWhatIf(payload, { signal: controller.signal });
        if (seq !== requestSequence || controller.signal.aborted) {
          return;
        }
        applyPreviewResponse(res);
      } catch (err) {
        if (seq !== requestSequence || controller.signal.aborted) {
          return;
        }
        calcErrorEl.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
        calcErrorEl.hidden = false;
        renderIdleOilPreview(previewHost);
      }
    });
  }

  async function calculateField(targetKey, triggerBtn) {
    calcErrorEl.hidden = true;
    const { parsed } = parseCalculatorValues();
    const otherKeys = ["liters", "unit_price", "total_cost"].filter((k) => k !== targetKey);
    const otherValid = otherKeys.every((k) => parsed[k] !== null && Number(parsed[k]) > 0);
    if (!otherValid) {
      calcErrorEl.textContent = t("heating_oil_whatif.invalid_numbers");
      calcErrorEl.hidden = false;
      return;
    }
    await executeWhatIfPreview(buildPayload(parsed, targetKey), triggerBtn);
  }

  function applyPreviewResponse(res) {
    calcState.computedField = res.computed_field || null;
    for (const key of ["liters", "unit_price", "total_cost"]) {
      if (res[key] != null) {
        calcState.values[key] = String(res[key]);
        if (inputRefs[key]) {
          inputRefs[key].value = formatFieldForInput(key, res[key], lang);
        }
      }
    }
    renderOilOutputs(outputsHost, {
      values: calcState.values,
      computedField: calcState.computedField,
      currency,
      lang,
    });
    renderOilWhatIfPreview(previewHost, res, currency, lang);
  }

  clearBtn.addEventListener("click", () => {
    ++requestSequence;
    activePreviewController?.abort();
    for (const key of Object.keys(FIELD_BY_KEY)) {
      calcState.values[key] = "";
      if (inputRefs[key]) {
        inputRefs[key].value = "";
      }
    }
    calcState.computedField = null;
    calcErrorEl.hidden = true;
    renderOilOutputs(outputsHost, { values: calcState.values, computedField: null, currency, lang });
    renderIdleOilPreview(previewHost);
  });
  calcForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    calcErrorEl.hidden = true;
    const { parsed, validKeys, invalidKeys } = parseCalculatorValues();
    if (invalidKeys.length > 0 || validKeys.length < 2) {
      calcErrorEl.textContent = t("heating_oil_whatif.invalid_numbers");
      calcErrorEl.hidden = false;
      return;
    }
    await executeWhatIfPreview(buildPayload(parsed), calcBtn);
  });
  renderOilOutputs(outputsHost, { values: calcState.values, computedField: null, currency, lang });
  renderIdleOilPreview(previewHost);
  const calculatorSection = createEl("section", { className: "card stack", "data-guide-id": "heating-oil-calculator" }, [
    createEl("div", { className: "card-header" }, [
      createEl("div", {}, [
        createEl("h2", { text: t("heating_oil_whatif.title") }),
        createEl("p", { className: "text-sm text-secondary", text: t("heating_oil_whatif.subtitle") }),
      ]),
      createEl("span", { className: "badge badge-info", text: t("heating_oil_whatif.what_if_badge") }),
    ]),
    calcForm,
  ]);
  const subTabPanel = createEl("div", { className: "stack", role: "tabpanel" });
  const subTabButtons = new Map();
  let highlightTimer = null;
  function focusLinkedRow(subTabId, selector) {
    activateSubTab(subTabId);
    if (highlightTimer) {
      globalThis.clearTimeout(highlightTimer);
      highlightTimer = null;
    }
    const targetRow = subTabPanel.querySelector(selector);
    if (!targetRow) return;
    for (const prev of subTabPanel.querySelectorAll("tr.is-highlighted")) {
      prev.classList.remove("is-highlighted");
    }
    targetRow.scrollIntoView({ behavior: "smooth", block: "center" });
    targetRow.classList.add("is-highlighted");
    highlightTimer = globalThis.setTimeout(() => {
      targetRow.classList.remove("is-highlighted");
      highlightTimer = null;
    }, 2400);
  }
  const purchasesTable = buildPurchasesTable(
    oil.purchases || [],
    currency,
    lang,
    canEdit,
    purchaseModal,
    detail.building_uuid,
    onRefresh,
    {
      onNavigateToBalance: (balanceUuid) =>
        focusLinkedRow("balances", `tr[data-balance-uuid="${balanceUuid}"]`),
    },
  );
  const balancesTable = buildBalancesTable(
    oil.balances || [],
    lang,
    canEdit,
    balanceModal,
    detail.building_uuid,
    onRefresh,
    {
      hasLinkedRecords: (oil.purchases || []).length > 0,
      currency,
      onNavigateToPurchase: (purchaseUuid) =>
        focusLinkedRow("purchases", `tr[data-purchase-uuid="${purchaseUuid}"]`),
    },
  );
  const subTabSpecs = [
    { id: "calculator", label: t("heating_oil_whatif.title") },
    { id: "purchases", label: t("oil_crud.purchases_history_title") },
    { id: "balances", label: t("oil_crud.balances_history_title") },
    { id: "settlements", label: t("oil_settlement.list_title") },
  ];
  function activateSubTab(subId) {
    onSubTabChange?.(subId);
    for (const [id, btn] of subTabButtons.entries()) {
      const selected = id === subId;
      btn.setAttribute("aria-selected", String(selected));
      btn.className = "oil-subtab-btn" + (selected ? " is-active" : "");
    }
    if (subId === "purchases") {
      setChildren(subTabPanel, [purchasesTable]);
    } else if (subId === "balances") {
      setChildren(subTabPanel, [balancesTable]);
    } else if (subId === "settlements") {
      setChildren(subTabPanel, [buildOilSettlementHistory({
        buildingUuid: detail.building_uuid,
        apartments: detail.apartments ?? [],
        lang,
        onEdit: settlementDialog ? (settlement, apartmentName) => settlementDialog.open({
          settlement, apartmentName, buildingUuid: detail.building_uuid,
          allocationProfiles: detail.allocation_profiles, tankDimensions,
        }) : null,
      })]);
    } else {
      setChildren(subTabPanel, [calculatorSection, previewHost]);
    }
  }
  const subTabBar = createEl(
    "div",
    { className: "oil-subtabs", role: "tablist", "data-guide-id": "building-oil-subtabs" },
    subTabSpecs.map((spec) => {
      const btn = createEl("button", {
        type: "button",
        role: "tab",
        className: "oil-subtab-btn",
        text: spec.label,
        onClick: () => activateSubTab(spec.id),
      });
      subTabButtons.set(spec.id, btn);
      return btn;
    }),
  );

  setChildren(host, [
    createEl("div", { className: "stack" }, [
      kpiCards,
      subTabBar,
      subTabPanel,
    ]),
  ]);
  activateSubTab(currentSubTab);
  return () => {
    ++requestSequence;
    activePreviewController?.abort();
    if (highlightTimer) {
      globalThis.clearTimeout(highlightTimer);
      highlightTimer = null;
    }
    purchaseModal?.destroy();
    balanceModal?.destroy();
    settlementDialog?.destroy();
  };
}
