import { createEl, setChildren } from "../core/ui_primitives.js";
import { formatDecimalDisplay, parseDecimalInput } from "../utils.js";

const todayIso = () => new Date().toISOString().slice(0, 10);
const fmtInput = (val, lang, decimals = 2) =>
  val != null ? formatDecimalDisplay(val, lang, { decimals, useGrouping: false }) : "";
const makeField = (id, labelText, controlEl) =>
  createEl("div", { className: "field" }, [createEl("label", { for: id, text: labelText }), controlEl]);
const decInput = (id, props = {}) => createEl("input", { id, type: "text", inputmode: "decimal", ...props });
const optEl = (value, text, selected = false) => createEl("option", { value, selected, text });

export function renderOilSettlementForm(ctx, {
  titleEl,
  bodyEl,
  errorEl,
  lang,
  t,
  renderPreviewBody,
  abortPendingPreview,
  invalidateReview,
  scheduleLivePreview,
  updatePrimaryButtonLabel,
}) {
  const isEdit = ctx.mode === "edit";
  const isMoveOut = ctx.settlementType === "move_out";
  const existing = ctx.settlement;
  titleEl.textContent = isEdit
    ? t(isMoveOut ? "oil_settlement.title_edit_move_out" : "oil_settlement.title_edit_move_in")
    : t(isMoveOut ? "oil_settlement.title_move_out" : "oil_settlement.title_move_in");
  const headerBadges = [createEl("span", {
    className: isMoveOut ? "badge badge-info" : "badge badge-warning",
    text: t(isMoveOut ? "oil_settlement.badge_move_out" : "oil_settlement.badge_move_in"),
  })];
  if (existing?.manual_override) headerBadges.push(createEl("span", { className: "badge badge-warning", text: t("oil_settlement.badge_manual_override") }));
  if (existing?.desync_warning) headerBadges.push(createEl("span", { className: "badge badge-danger", text: t("oil_settlement.badge_desync_warning") }));

  const defaultDate = existing?.settlement_date || ctx.defaultDate || (isMoveOut ? ctx.lease?.end_date || todayIso() : ctx.lease?.start_date || todayIso());
  ctx.dateInput = createEl("input", { id: "oil-stl-date", type: "date", required: true, value: String(defaultDate).slice(0, 10) });
  ctx.dueDateInput = createEl("input", { id: "oil-stl-due-date", type: "date", value: "" });
  const initMethod = existing?.valuation_method === "fifo" ? "fifo_layers" : (existing?.valuation_method || "fifo_layers");
  ctx.methodSelect = createEl("select", { id: "oil-stl-method" }, [
    optEl("fifo_layers", t("oil_settlement.method_fifo_layers"), initMethod === "fifo_layers"),
    isMoveOut ? null : optEl("weighted_average", t("oil_settlement.method_weighted_average"), initMethod === "weighted_average"),
    isMoveOut ? null : optEl("manual", t("oil_settlement.method_manual"), initMethod === "manual"),
  ].filter(Boolean));

  const initLiters = fmtInput(existing?.remaining_liters, lang, 2);
  const initCm = initLiters && ctx.cmFactor > 0 ? fmtInput(Number(existing.remaining_liters) / ctx.cmFactor, lang, 1) : "";
  ctx.qtySource = "liters";
  ctx.levelCmInput = decInput("oil-stl-level-cm", { value: initCm, placeholder: t("oil_settlement.level_cm_placeholder") });
  ctx.litersInput = decInput("oil-stl-liters", { value: initLiters, placeholder: t("oil_settlement.remaining_liters_placeholder") });
  const hintText = ctx.cmFactor > 0 ? t("oil_settlement.cm_liters_factor_hint", { factor: formatDecimalDisplay(ctx.cmFactor, lang, { decimals: 2 }) }) : "";
  ctx.factorHintEl = createEl("p", { className: "text-xs text-muted", hidden: !(ctx.cmFactor > 0), text: hintText });
  const isMoveIn = ctx.settlementType === "move_in";
  ctx.profileSelect = isMoveIn ? createEl("select", { id: "oil-stl-profile" }, [
    optEl("", t("oil_settlement.select_profile_option")),
    ...ctx.profiles.map((p) => optEl(p.public_uuid, p.name)),
  ]) : null;
  ctx.sharePctInput = isMoveIn ? decInput("oil-stl-share-pct", { value: fmtInput(existing?.share_pct, lang, 2), placeholder: t("oil_settlement.share_pct_placeholder") }) : null;
  ctx.unitPriceInput = decInput("oil-stl-unit-price", {
    dataset: { currency: ctx.currency, currencyDecimals: "4" },
    value: initMethod === "manual" ? fmtInput(existing?.effective_unit_price, lang, 4) : "",
  });
  ctx.fallbackPriceInput = decInput("oil-stl-fallback-price", { dataset: { currency: ctx.currency, currencyDecimals: "4" }, value: "" });
  const unitPriceField = makeField("oil-stl-unit-price", t("oil_settlement.unit_price_label"), ctx.unitPriceInput);
  const fallbackPriceField = makeField("oil-stl-fallback-price", t("oil_settlement.fallback_unit_price_label"), ctx.fallbackPriceInput);
  const syncMethodVisibility = () => {
    const manual = ctx.methodSelect.value === "manual";
    unitPriceField.hidden = !manual;
    fallbackPriceField.hidden = manual;
  };
  syncMethodVisibility();

  ctx.allowOffsetInput = createEl("input", { id: "oil-stl-allow-offset", type: "checkbox", checked: true });
  ctx.prioritizeOilInput = createEl("input", { id: "oil-stl-prio-oil", type: "checkbox", checked: true });
  const moveOutBox = isMoveOut ? createEl("div", { className: "stack" }, [
    createEl("label", { className: "cluster text-sm", for: "oil-stl-allow-offset" }, [ctx.allowOffsetInput, createEl("span", { text: t("oil_settlement.allow_offset_label") })]),
    createEl("label", { className: "cluster text-sm", for: "oil-stl-prio-oil" }, [ctx.prioritizeOilInput, createEl("span", { text: t("oil_settlement.prioritize_oil_debts_label") })]),
  ]) : null;
  ctx.notesInput = createEl("textarea", { id: "oil-stl-notes", rows: 2, maxlength: 500, value: existing?.notes || "" });
  ctx.previewHost = createEl("section", { className: "card stack oil-settlement-preview" }, [
    existing
      ? createEl("div", { className: "stack" }, renderPreviewBody(existing, ctx.settlementType, ctx.currency, lang))
      : createEl("p", { className: "text-sm text-secondary", text: t("oil_settlement.preview_idle_hint") }),
  ]);

  let editControls = null;
  if (isEdit) {
    const curStatus = existing?.status || "confirmed";
    ctx.statusSelect = createEl("select", { id: "oil-stl-status" }, [
      optEl("confirmed", t("oil_settlement.status_confirmed"), curStatus === "confirmed"),
      optEl("settled", t("oil_settlement.status_settled"), curStatus === "settled"),
      optEl("void", t("oil_settlement.status_void"), curStatus === "void"),
    ]);
    ctx.manualOverrideInput = createEl("input", { id: "oil-stl-manual-override", type: "checkbox", checked: Boolean(ctx.initialManualOverride ?? existing?.manual_override) });
    ctx.manualPriceInput = decInput("oil-stl-manual-price", { dataset: { currency: ctx.currency, currencyDecimals: "4" }, value: fmtInput(existing?.effective_unit_price, lang, 4) });
    ctx.manualGrossInput = decInput("oil-stl-manual-gross", { dataset: { currency: ctx.currency }, value: fmtInput(existing?.gross_amount, lang, 2) });
    ctx.manualOffsetInput = decInput("oil-stl-manual-offset", { dataset: { currency: ctx.currency }, value: fmtInput(existing?.offset_amount ?? "0", lang, 2) });
    ctx.manualNetInput = decInput("oil-stl-manual-net", { dataset: { currency: ctx.currency }, value: fmtInput(existing?.net_amount, lang, 2) });
    const recalcManualNet = () => {
      const gross = parseDecimalInput(ctx.manualGrossInput.value);
      const offset = isMoveOut ? (parseDecimalInput(ctx.manualOffsetInput.value) ?? "0") : "0";
      if (gross !== null && offset !== null && Number(gross) >= Number(offset)) ctx.manualNetInput.value = fmtInput(Number(gross) - Number(offset), lang, 2);
    };
    ctx.manualGrossInput.addEventListener("input", recalcManualNet);
    ctx.manualOffsetInput.addEventListener("input", recalcManualNet);
    const warningBox = createEl("div", { className: "alert alert-warning", role: "alert", text: t("oil_settlement.manual_override_warning") });
    const autoSyncNote = createEl("p", { className: "text-xs text-secondary", hidden: ctx.manualOverrideInput.checked, text: t("oil_settlement.auto_sync_hint") });
    const manualFieldsGrid = createEl("div", { className: "form-grid-2" }, [
      makeField("oil-stl-manual-price", t("oil_settlement.unit_price_label"), ctx.manualPriceInput),
      makeField("oil-stl-manual-gross", t("oil_settlement.gross_amount_label"), ctx.manualGrossInput),
      isMoveOut ? makeField("oil-stl-manual-offset", t("oil_settlement.offset_amount_label"), ctx.manualOffsetInput) : null,
      makeField("oil-stl-manual-net", t("oil_settlement.net_amount_label"), ctx.manualNetInput),
    ].filter(Boolean));
    const manualSection = createEl("div", { className: "stack", hidden: !ctx.manualOverrideInput.checked }, [warningBox, manualFieldsGrid]);
    ctx.manualOverrideInput.addEventListener("change", () => {
      const active = ctx.manualOverrideInput.checked;
      manualSection.hidden = !active;
      autoSyncNote.hidden = active;
      if (active) {
        const source = ctx.latestPreview || existing;
        if (source) {
          ctx.manualPriceInput.value = fmtInput(source.effective_unit_price, lang, 4);
          ctx.manualGrossInput.value = fmtInput(source.gross_amount, lang, 2);
          ctx.manualOffsetInput.value = fmtInput(source.offset_amount ?? "0", lang, 2);
          ctx.manualNetInput.value = fmtInput(source.net_amount, lang, 2);
        }
        abortPendingPreview();
      } else scheduleLivePreview(ctx);
    });
    editControls = createEl("div", { className: "card stack" }, [
      makeField("oil-stl-status", t("oil_settlement.status_label"), ctx.statusSelect),
      autoSyncNote,
      createEl("label", { className: "cluster text-sm", for: "oil-stl-manual-override" }, [
        ctx.manualOverrideInput, createEl("strong", { text: t("oil_settlement.manual_override_toggle") }),
      ]),
      manualSection,
    ]);
  }

  ctx.levelCmInput.addEventListener("input", () => {
    ctx.qtySource = "cm";
    const parsed = parseDecimalInput(ctx.levelCmInput.value);
    if (ctx.cmFactor > 0) ctx.litersInput.value = parsed !== null && Number(parsed) >= 0 ? fmtInput(Number(parsed) * ctx.cmFactor, lang, 2) : "";
    invalidateReview(ctx);
    scheduleLivePreview(ctx);
  });
  ctx.litersInput.addEventListener("input", () => {
    ctx.qtySource = "liters";
    const parsed = parseDecimalInput(ctx.litersInput.value);
    if (ctx.cmFactor > 0) ctx.levelCmInput.value = parsed !== null && Number(parsed) >= 0 ? fmtInput(Number(parsed) / ctx.cmFactor, lang, 1) : "";
    invalidateReview(ctx);
    scheduleLivePreview(ctx);
  });
  ctx.methodSelect.addEventListener("change", () => {
    syncMethodVisibility();
    invalidateReview(ctx);
    scheduleLivePreview(ctx);
  });
  const onInputOrChange = () => {
    invalidateReview(ctx);
    scheduleLivePreview(ctx);
  };
  ctx.profileSelect?.addEventListener("change", () => {
    if (ctx.profileSelect.value) ctx.sharePctInput.value = "";
    onInputOrChange();
  });
  for (const ctrl of [ctx.dateInput, ctx.dueDateInput, ctx.sharePctInput, ctx.unitPriceInput, ctx.fallbackPriceInput, ctx.allowOffsetInput, ctx.prioritizeOilInput, ctx.notesInput].filter(Boolean)) {
    ctrl.addEventListener("input", onInputOrChange);
    ctrl.addEventListener("change", onInputOrChange);
  }

  const subtitleText = [ctx.apartmentName, ctx.tenantName].filter(Boolean).join(" · ");
  ctx.fieldsetEl = createEl("fieldset", { className: "stack" }, [
    createEl("div", { className: "form-grid-3" }, [
      makeField("oil-stl-date", t("oil_settlement.settlement_date_label"), ctx.dateInput),
      makeField("oil-stl-due-date", t("oil_settlement.due_date_label"), ctx.dueDateInput),
      makeField("oil-stl-method", t("oil_settlement.valuation_method_label"), ctx.methodSelect),
    ]),
    createEl("div", { className: "form-grid-2" }, [
      makeField("oil-stl-level-cm", t("oil_settlement.level_cm_label"), ctx.levelCmInput),
      makeField("oil-stl-liters", t("oil_settlement.remaining_liters_label"), ctx.litersInput),
    ]),
    ctx.factorHintEl,
    createEl("div", { className: "form-grid-3" }, [
      isMoveIn ? makeField("oil-stl-profile", t("oil_settlement.allocation_profile_label"), ctx.profileSelect) : null,
      isMoveIn ? makeField("oil-stl-share-pct", t("oil_settlement.share_pct_label"), ctx.sharePctInput) : null,
      unitPriceField, fallbackPriceField,
    ].filter(Boolean)),
    moveOutBox, editControls,
    makeField("oil-stl-notes", t("oil_settlement.notes_label"), ctx.notesInput),
  ].filter(Boolean));
  setChildren(bodyEl, [
    errorEl,
    createEl("div", { className: "cluster", style: { justifyContent: "space-between" } }, [
      subtitleText ? createEl("span", { className: "text-sm text-secondary", text: subtitleText }) : createEl("span"),
      createEl("div", { className: "cluster" }, headerBadges),
    ]),
    ctx.fieldsetEl,
    ctx.previewHost,
  ]);
  updatePrimaryButtonLabel(ctx);
}
