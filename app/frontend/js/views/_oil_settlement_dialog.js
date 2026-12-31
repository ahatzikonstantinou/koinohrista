/** Shared native dialog for Move-In / Move-Out heating-oil settlements. */
import {
  ApiError, confirmMoveInOilSettlement, confirmMoveOutOilSettlement, fetchBuildingDetail,
  fetchOilSettlement, fetchOilSettlements, generateIdempotencyKey,
  previewMoveInOilSettlement, previewMoveOutOilSettlement, updateOilSettlement,
} from "../core/api.js";
import { formatLocalizedDate, getLanguage, t } from "../core/i18n.js";
import { renderOilSettlementForm } from "./_oil_settlement_dialog_form.js";
import { closeDialog, createEl, openDialog, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay, parseDecimalInput } from "../utils.js";

const SHARE_SOURCE_KEYS = {
  oil_purchase_allocation: "oil_settlement.share_source_oil_purchase_allocation",
  move_in_fallback: "oil_settlement.share_source_move_in_fallback",
  move_in_share: "oil_settlement.share_source_move_in_share",
  default_fallback: "oil_settlement.share_source_default_fallback",
  closed_unit_excluded: "oil_settlement.share_source_closed_unit_excluded",
};
const ORIGIN_LABEL_KEYS = {
  oil_purchase: "oil_settlement.origin_oil_purchase", oil_move_in: "oil_settlement.origin_oil_move_in",
  common_charge: "oil_settlement.origin_common_charge", specific_bill: "oil_settlement.origin_specific_bill",
};
const RESERVE_ENTRY_KEYS = {
  withdrawal: "oil_settlement.reserve_entry_withdrawal", offset_recovery: "oil_settlement.reserve_entry_offset_recovery",
  contribution: "oil_settlement.reserve_entry_contribution", replenishment: "oil_settlement.reserve_entry_replenishment",
};

function resolveCmFactor(dims) {
  const explicit = Number(dims?.litersPerCm || 0);
  if (Number.isFinite(explicit) && explicit > 0) return explicit;
  const len = Number(dims?.lengthCm ?? dims?.oil_tank_length_cm ?? 0);
  const wid = Number(dims?.widthCm ?? dims?.oil_tank_width_cm ?? 0);
  if (len > 0 && wid > 0) return (len * wid) / 1000;
  const cap = Number(dims?.capacityLiters ?? dims?.oil_tank_capacity_liters ?? 0);
  const height = Number(dims?.heightCm ?? dims?.oil_tank_height_cm ?? 0);
  return cap > 0 && height > 0 ? cap / height : 0;
}

function renderTable(titleKey, columns, rows) {
  if (!rows.length) return null;
  return createEl("div", { className: "stack" }, [
    createEl("h4", { text: t(titleKey) }),
    createEl("div", { className: "data-table-wrap" }, [createEl("table", { className: "data-table" }, [
      createEl("thead", {}, [createEl("tr", {}, columns.map((text) => createEl("th", { scope: "col", text })))]),
      createEl("tbody", {}, rows),
    ])]),
  ]);
}

function renderLayersTable(layers, currency, lang) {
  if (!Array.isArray(layers) || !layers.length) return null;
  const columns = ["date", "liters", "price", "tank_value", "share", "tenant_liters", "tenant_amount"]
    .map((key) => t(`oil_settlement.layer_col_${key}`));
  const rows = layers.map((layer) => {
    const source = SHARE_SOURCE_KEYS[layer.share_source] || SHARE_SOURCE_KEYS.default_fallback;
    const label = layer.purchase_date ? formatLocalizedDate(layer.purchase_date, lang) : t("oil_settlement.layer_fallback_date");
    return createEl("tr", {}, [
      createEl("td", { "data-label": columns[0], text: label }),
      createEl("td", { className: "num", "data-label": columns[1], text: t("units.liters_unit", { liters: formatDecimalDisplay(layer.liters_used, lang, { decimals: 2 }) }) }),
      createEl("td", { className: "num", "data-label": columns[2], text: formatCurrency(layer.unit_price, currency, lang, { minimumFractionDigits: 2, maximumFractionDigits: 4 }) }),
      createEl("td", { className: "num", "data-label": columns[3], text: formatCurrency(layer.layer_tank_value, currency, lang) }),
      createEl("td", { "data-label": columns[4], text: `${formatDecimalDisplay(layer.share_pct, lang, { decimals: 2 })}% ${t(source)}` }),
      createEl("td", { className: "num", "data-label": columns[5], text: t("units.liters_unit", { liters: formatDecimalDisplay(layer.tenant_liters, lang, { decimals: 2 }) }) }),
      createEl("td", { "data-label": columns[6] }, [createEl("strong", { className: "num", text: formatCurrency(layer.tenant_amount, currency, lang) })]),
    ]);
  });
  return renderTable("oil_settlement.layers_title", columns, rows);
}

function renderPayersTable(payers, settlementType, currency, lang) {
  if (!Array.isArray(payers) || !payers.length) return null;
  const keys = settlementType === "move_out"
    ? ["name", "split", "gross", "offset", "net"] : ["name", "split", "gross", "net"];
  const columns = keys.map((key) => t(`oil_settlement.payer_col_${key}`));
  const rows = payers.map((payer) => {
    const cur = payer.currency || currency;
    const offsets = Array.isArray(payer.offsets) ? payer.offsets : (payer.offset_details || []);
    const offsetText = offsets.map((offset) => t("oil_settlement.offset_detail_line", {
      description: offset.description || t(ORIGIN_LABEL_KEYS[offset.origin_type] || "oil_settlement.origin_specific_bill"),
      due_date: formatLocalizedDate(offset.due_date, lang),
      amount: formatCurrency(offset.applied_amount, cur, lang),
    })).join("; ");
    const cells = [
      createEl("td", { "data-label": columns[0], text: payer.payer_name }),
      createEl("td", { className: "num", "data-label": columns[1], text: `${formatDecimalDisplay(payer.split_pct, lang, { decimals: 2 })}%` }),
      createEl("td", { className: "num", "data-label": columns[2], text: formatCurrency(payer.gross_amount, cur, lang) }),
    ];
    if (settlementType === "move_out") cells.push(createEl("td", { "data-label": columns[3], text: `${formatCurrency(payer.offset_amount || "0", cur, lang)}${offsetText ? ` — ${offsetText}` : ""}` }));
    cells.push(createEl("td", { "data-label": columns[columns.length - 1] }, [createEl("strong", { className: "num", text: formatCurrency(payer.net_amount, cur, lang) })]));
    return createEl("tr", { "data-lease-payer-uuid": payer.lease_payer_uuid || "" }, cells);
  });
  return renderTable("oil_settlement.payers_title", columns, rows);
}

function renderPreviewBody(data, settlementType, fallbackCurrency, lang) {
  const currency = data.currency || fallbackCurrency || "EUR";
  const moveOut = settlementType === "move_out";
  const metrics = [
    ["metric_tank_value", data.tank_total_value], ["metric_effective_price", data.effective_unit_price],
    ["metric_effective_share", `${formatDecimalDisplay(data.effective_share_pct ?? data.share_pct ?? "0", lang, { decimals: 2 })}%`],
    [moveOut ? "metric_gross_refund" : "metric_gross_charge", data.gross_amount],
    ...(moveOut ? [["metric_offset", data.offset_amount], ["metric_net_refund", data.net_amount]] : [["metric_net_charge", data.net_amount]]),
  ].map(([key, value]) => [t(`oil_settlement.${key}`), key === "metric_effective_share" ? value : formatCurrency(value, currency, lang)]);
  const reserve = data.reserve_movements || data.reserve_entries || [];
  return [
    createEl("h3", { text: t("oil_settlement.preview_title") }),
    createEl("div", { className: "summary-metrics" }, metrics.map(([label, value]) => createEl("div", { className: "summary-metric" }, [
      createEl("span", { className: "text-xs text-secondary", text: label }), createEl("strong", { className: "num", text: value }),
    ]))),
    renderLayersTable(data.layers, currency, lang), renderPayersTable(data.payers, settlementType, currency, lang),
    reserve.length ? createEl("div", { className: "stack" }, [
      createEl("h4", { text: t("oil_settlement.reserve_movements_title") }),
      createEl("ul", { className: "stack text-sm" }, reserve.map((movement) => createEl("li", { className: "cluster", style: { justifyContent: "space-between" } }, [
        createEl("span", { text: t(RESERVE_ENTRY_KEYS[movement.entry_type] || RESERVE_ENTRY_KEYS.withdrawal) }),
        createEl("strong", { className: "num", text: formatCurrency(movement.amount, movement.currency || currency, lang) }),
      ]))),
    ]) : null,
  ].filter(Boolean);
}

export function createOilSettlementDialog({ hostContainer, dialogHost, onSaved } = {}) {
  const mountTarget = hostContainer || dialogHost || globalThis.document?.getElementById("shell-dialog-host") || globalThis.document?.body;
  const titleEl = createEl("h2", { id: "oil-settlement-modal-title" });
  const closeBtn = createEl("button", { type: "button", className: "btn btn-ghost btn-icon", "data-dialog-close": true, "aria-label": t("actions.close"), text: "×" });
  const errorEl = createEl("div", { className: "alert alert-danger", role: "alert", tabindex: -1, hidden: true });
  const bodyEl = createEl("div", { className: "dialog-body stack" });
  const cancelBtn = createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") });
  const primaryBtn = createEl("button", { type: "button", className: "btn btn-primary" });
  const formEl = createEl("form", { id: "oil-settlement-form", novalidate: true }, [bodyEl, createEl("div", { className: "dialog-footer" }, [cancelBtn, primaryBtn])]);
  const dialogEl = createEl("dialog", { id: "oil-settlement-modal", "aria-labelledby": "oil-settlement-modal-title" }, [createEl("div", { className: "dialog-header" }, [titleEl, closeBtn]), formEl]);
  mountTarget?.appendChild(dialogEl);
  const teardown = setupDialog(dialogEl, { closeOnBackdrop: true });
  let state = null; let liveTimer = null; let requestSequence = 0; let activeController = null;

  function abortPendingPreview() { if (liveTimer) clearTimeout(liveTimer); liveTimer = null; requestSequence += 1; activeController?.abort(); activeController = null; }
  function showError(message) { errorEl.textContent = message || ""; errorEl.hidden = !message; if (message) errorEl.focus(); }
  function updatePrimaryButtonLabel(ctx) { primaryBtn.textContent = ctx.mode === "edit" ? t("actions.save") : t(ctx.reviewed ? (ctx.settlementType === "move_out" ? "oil_settlement.confirm_move_out_btn" : "oil_settlement.confirm_move_in_btn") : "oil_settlement.preview_btn"); }
  function invalidateReview(ctx) { ctx.reviewed = null; updatePrimaryButtonLabel(ctx); }
  function buildPreviewPayload(ctx, reportErrors = false) {
    if (!ctx.dateInput.value) { if (reportErrors) showError(t("oil_settlement.validation_date_required")); return null; }
    const cm = parseDecimalInput(ctx.levelCmInput.value); const liters = parseDecimalInput(ctx.litersInput.value);
    const hasCm = cm !== null && Number(cm) >= 0; const hasLiters = liters !== null && Number(liters) >= 0;
    if (!hasCm && !hasLiters) { if (reportErrors) showError(t("oil_settlement.validation_measurement_required")); return null; }
    const method = ctx.methodSelect.value; const unitPrice = parseDecimalInput(ctx.unitPriceInput.value);
    if (method === "manual" && (unitPrice === null || Number(unitPrice) <= 0)) { if (reportErrors) showError(t("oil_settlement.validation_unit_price_required")); return null; }
    const fallback = parseDecimalInput(ctx.fallbackPriceInput.value);
    const payload = { lease_uuid: ctx.leaseUuid, settlement_date: ctx.dateInput.value, level_cm: hasCm ? cm : null, remaining_liters: ctx.qtySource === "cm" && hasCm ? null : (hasLiters ? liters : null), valuation_method: method, unit_price: method === "manual" ? unitPrice : null, fallback_unit_price: method !== "manual" && fallback !== null && Number(fallback) > 0 ? fallback : null, due_date: ctx.dueDateInput.value || null, notes: ctx.notesInput.value.trim() || null };
    if (ctx.settlementType === "move_in") {
      const share = parseDecimalInput(ctx.sharePctInput.value);
      const validShare = share !== null && Number(share) >= 0 && Number(share) <= 100;
      if ((!validShare && share !== null) || (!validShare && !ctx.profileSelect.value)) {
        if (reportErrors) showError(t("oil_settlement.validation_participation_required"));
        return null;
      }
      payload.share_pct = validShare ? share : null;
      payload.allocation_profile_uuid = ctx.profileSelect.value || null;
    }
    if (ctx.settlementType === "move_out") {
      delete payload.unit_price;
      payload.allow_offset = Boolean(ctx.allowOffsetInput.checked);
      payload.prioritize_oil_debts = Boolean(ctx.prioritizeOilInput.checked);
    }
    return payload;
  }
  async function runLivePreview(ctx, reportErrors = false) {
    if (ctx !== state || !dialogEl.open || ctx.manualOverrideInput?.checked) return null;
    const payload = buildPreviewPayload(ctx, reportErrors); if (!payload) return null;
    activeController?.abort(); const controller = new AbortController(); activeController = controller; const sequence = ++requestSequence;
    try {
      const fn = ctx.settlementType === "move_out" ? previewMoveOutOilSettlement : previewMoveInOilSettlement;
      const preview = await fn(ctx.buildingUuid, payload, { signal: controller.signal });
      if (sequence !== requestSequence || controller.signal.aborted || ctx !== state) return null;
      showError(""); const lang = getLanguage();
      if (preview.level_cm > 0 && preview.remaining_liters >= 0 && !ctx.cmFactor) { ctx.cmFactor = Number(preview.remaining_liters) / Number(preview.level_cm); ctx.factorHintEl.textContent = t("oil_settlement.cm_liters_factor_hint", { factor: formatDecimalDisplay(ctx.cmFactor, lang, { decimals: 2 }) }); ctx.factorHintEl.hidden = false; }
      ctx.latestPreview = preview; ctx.reviewed = { payloadKey: JSON.stringify(payload), payload, fingerprint: preview.fingerprint }; if (ctx.retryState?.payloadKey !== ctx.reviewed.payloadKey) ctx.retryState = { payloadKey: ctx.reviewed.payloadKey, key: generateIdempotencyKey() };
      updatePrimaryButtonLabel(ctx); setChildren(ctx.previewHost, renderPreviewBody(preview, ctx.settlementType, ctx.currency, lang)); return preview;
    } catch (error) { if (sequence === requestSequence && !controller.signal.aborted && ctx === state) showError(error instanceof ApiError ? error.userMessage : t("errors.unknown_error")); return null; }
  }
  function scheduleLivePreview(ctx) { if (liveTimer) clearTimeout(liveTimer); if (ctx.manualOverrideInput?.checked) return; if (!buildPreviewPayload(ctx)) { abortPendingPreview(); return; } liveTimer = setTimeout(() => { liveTimer = null; void runLivePreview(ctx); }, 300); }
  async function executeSave(ctx, action, onConflict) { ctx.busy = true; ctx.fieldsetEl.disabled = true; primaryBtn.disabled = true; try { await action(); } catch (error) { if (ctx === state) onConflict && error instanceof ApiError && error.isConflict ? onConflict() : showError(error instanceof ApiError ? error.userMessage : t("errors.unknown_error")); } finally { ctx.busy = false; ctx.fieldsetEl.disabled = false; if (ctx === state) primaryBtn.disabled = false; } }
  async function handlePrimaryAction() {
    const ctx = state; if (!ctx || ctx.busy) return; showError("");
    if (ctx.mode === "edit") {
      if (!ctx.dateInput.value) return showError(t("oil_settlement.validation_date_required"));
      let patch;
      if (ctx.manualOverrideInput.checked) {
        const gross = parseDecimalInput(ctx.manualGrossInput.value); const offset = ctx.settlementType === "move_out" ? (parseDecimalInput(ctx.manualOffsetInput.value) ?? "0") : "0"; const net = parseDecimalInput(ctx.manualNetInput.value);
        if (gross === null || Number(gross) < 0 || offset === null || Number(offset) < 0 || Number(offset) > Number(gross) || (net !== null && Number(net) < 0)) return showError(t("oil_settlement.validation_manual_amounts"));
        patch = { manual_override: true, settlement_date: ctx.dateInput.value, remaining_liters: parseDecimalInput(ctx.litersInput.value) || undefined, share_pct: ctx.sharePctInput ? parseDecimalInput(ctx.sharePctInput.value) || undefined : undefined, effective_unit_price: parseDecimalInput(ctx.manualPriceInput.value) || undefined, gross_amount: gross, offset_amount: offset, net_amount: net || undefined, status: ctx.statusSelect.value, notes: ctx.notesInput.value.trim() || null };
      } else if (ctx.statusSelect.value === "void") patch = { manual_override: false, status: "void", notes: ctx.notesInput.value.trim() || null };
      else { const base = buildPreviewPayload(ctx, true); if (!base) return; const { lease_uuid: _leaseUuid, ...fields } = base; patch = { ...fields, status: ctx.statusSelect.value, manual_override: false }; }
      return executeSave(ctx, async () => { abortPendingPreview(); const saved = await updateOilSettlement(ctx.buildingUuid, ctx.settlementUuid, patch); if (dialogEl.open) closeDialog(dialogEl, "saved"); showToast(t("oil_settlement.updated_toast"), { variant: "success" }); await onSaved?.(saved); });
    }
    const payload = buildPreviewPayload(ctx, true); if (!payload) return; const payloadKey = JSON.stringify(payload);
    if (!ctx.reviewed || ctx.reviewed.payloadKey !== payloadKey) { await runLivePreview(ctx, true); return; }
    if (ctx.retryState?.payloadKey !== payloadKey) ctx.retryState = { payloadKey, key: generateIdempotencyKey() };
    return executeSave(ctx, async () => { const confirm = ctx.settlementType === "move_out" ? confirmMoveOutOilSettlement : confirmMoveInOilSettlement; const saved = await confirm(ctx.buildingUuid, { ...ctx.reviewed.payload, preview_fingerprint: ctx.reviewed.fingerprint }, { idempotencyKey: ctx.retryState.key }); if (dialogEl.open) closeDialog(dialogEl, "saved"); showToast(t(ctx.settlementType === "move_out" ? "oil_settlement.saved_move_out_toast" : "oil_settlement.saved_move_in_toast"), { variant: "success" }); await onSaved?.(saved); }, () => { invalidateReview(ctx); ctx.retryState = null; showError(t("oil_settlement.stale_preview_error")); });
  }
  formEl.addEventListener("submit", (event) => { event.preventDefault(); void handlePrimaryAction(); }); primaryBtn.addEventListener("click", () => void handlePrimaryAction());
  const renderForm = (ctx) => renderOilSettlementForm(ctx, { titleEl, bodyEl, errorEl, lang: getLanguage(), t, renderPreviewBody, abortPendingPreview, invalidateReview, scheduleLivePreview, updatePrimaryButtonLabel });
  return {
    async open(options = {}) {
      abortPendingPreview(); showError(""); const buildingUuid = options.buildingUuid || options.lease?.building_uuid || options.settlement?.building_uuid || ""; const editing = Boolean(options.mode === "edit" || options.settlement || options.settlementUuid || options.expenseBillUuid); const inferredType = options.settlementType || options.settlement?.settlement_type || (options.originType === "oil_move_out" ? "move_out" : "move_in");
      const ctx = { mode: editing ? "edit" : "create", buildingUuid, settlementType: inferredType === "move_out" ? "move_out" : "move_in", lease: options.lease || null, leaseUuid: options.leaseUuid || options.lease?.public_uuid || options.settlement?.lease_uuid || "", apartmentName: options.apartmentName || options.lease?.apartment_name || "", tenantName: options.tenantName || options.lease?.tenant_name || "", currency: options.currency || options.settlement?.currency || options.lease?.currency || "EUR", defaultDate: options.defaultDate || null, settlement: options.settlement || null, settlementUuid: options.settlementUuid || options.settlement?.public_uuid || "", initialManualOverride: options.initialManualOverride, cmFactor: resolveCmFactor(options.tankDimensions), profiles: Array.isArray(options.allocationProfiles) ? options.allocationProfiles : [], reviewed: null, latestPreview: null, retryState: null, busy: false };
      state = ctx; primaryBtn.disabled = false; renderForm(ctx); openDialog(dialogEl);
      const tasks = [];
      if (buildingUuid && (!ctx.cmFactor || !ctx.profiles.length)) tasks.push(fetchBuildingDetail(buildingUuid).then((detail) => { if (ctx !== state || !detail) return; if (!ctx.cmFactor) ctx.cmFactor = resolveCmFactor(detail); if (!ctx.profiles.length && Array.isArray(detail.allocation_profiles)) ctx.profiles = detail.allocation_profiles; if (detail.base_currency && !options.currency) ctx.currency = detail.base_currency; }).catch(() => null));
      if (editing && buildingUuid && ctx.settlementUuid) tasks.push(fetchOilSettlement(buildingUuid, ctx.settlementUuid).then((settlement) => { if (ctx !== state || !settlement) return; Object.assign(ctx, { settlement, settlementType: settlement.settlement_type, leaseUuid: settlement.lease_uuid, currency: settlement.currency || ctx.currency }); }));
      if (editing && buildingUuid && !ctx.settlementUuid && options.expenseBillUuid) tasks.push(fetchOilSettlements(buildingUuid, { leaseUuid: ctx.leaseUuid || null }).then((items) => { const match = (items || []).find((item) => item.expense_bill_uuid === options.expenseBillUuid); if (!match) throw new ApiError({ status: 404, userMessage: t("oil_settlement.not_found_error") }); Object.assign(ctx, { settlement: match, settlementUuid: match.public_uuid, settlementType: match.settlement_type, leaseUuid: match.lease_uuid, currency: match.currency || ctx.currency }); }));
      if (tasks.length) { try { await Promise.all(tasks); if (ctx !== state || !dialogEl.open) return; renderForm(ctx); } catch (error) { if (ctx === state) showError(error instanceof ApiError ? error.userMessage : t("errors.unknown_error")); return; } }
      if (ctx.mode === "edit" && ctx.settlement && !ctx.manualOverrideInput?.checked) void runLivePreview(ctx);
    },
    destroy() { abortPendingPreview(); state = null; teardown(); dialogEl.remove(); },
  };
}
