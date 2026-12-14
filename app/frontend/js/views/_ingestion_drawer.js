/**
 * Koinohrista v2 — Bill Ingestion Review & 1-to-N Split Side Drawer (`<dialog class="dialog-drawer">`).
 * Coordinates `<dialog>` lifecycle, 1-to-N Split line management, and `confirmIngestionJob` /
 * `discardIngestionJob` submission using helpers from `./_ingestion_drawer_lines.js`.
 * Keeps guide attributes strictly outside `<dialog>` per Top-Layer guide contract.
 */

import { ApiError, confirmIngestionJob, discardIngestionJob, withButtonLock } from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay } from "../utils.js";
import {
  buildInvoiceDetailsSection,
  buildSplitLineCard,
  centsToCanonicalStr,
  computeSplitSumState,
  createInitialLine,
  decimalStrToCents,
  validateAndBuildConfirmPayload,
} from "./_ingestion_drawer_lines.js";

export { centsToCanonicalStr, computeSplitSumState, decimalStrToCents };

/**
 * Create a Bill Ingestion Review & 1-to-N Split Drawer controller mounted in `hostContainer`.
 * @param {{ hostContainer: HTMLElement, store: any }} opts
 */
export function createIngestionDrawerController({ hostContainer, store }) {
  let currentJob = null;
  let currentContext = null;
  let currentOnDone = null;
  let totalAmountRaw = "";
  let invoiceMeta = {
    provider_name: "",
    contract_number: "",
    payment_reference_code: "",
    bill_date: "",
    due_date: "",
    provider_paid_date: "",
    notes: "",
  };
  let lines = [];
  let destroyed = false;

  const titleEl = createEl("h2", { id: "ingestion-drawer-title", text: t("ingestion.drawer_title") });
  const closeBtn = createEl("button", {
    type: "button",
    className: "btn btn-ghost btn-icon",
    "data-dialog-close": true,
    "aria-label": t("actions.close"),
    text: "×",
  });
  const errorAlert = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const headerMetaEl = createEl("div", { className: "cluster" });
  const warningsHostEl = createEl("div", { className: "ingestion-warnings-list" });
  const totalInputEl = /** @type {HTMLInputElement} */ (
    createEl("input", {
      type: "text",
      inputmode: "decimal",
      id: "ingestion-drawer-total",
      autocomplete: "off",
      required: true,
    })
  );
  const totalLabelEl = createEl("label", { for: "ingestion-drawer-total", text: t("ingestion.total_amount_label") });
  const detailsHostEl = createEl("div", {});
  const sumBarEl = createEl("div", { className: "ingestion-sum-bar" });
  const linesHostEl = createEl("div", { className: "ingestion-split-list stack" });
  const splitTitleEl = createEl("h3", { text: t("ingestion.split_lines_title") });
  const addLineBtn = createEl("button", { type: "button", className: "btn btn-secondary", text: t("ingestion.add_split_line") });
  const discardBtn = createEl("button", { type: "button", className: "btn btn-danger", text: t("ingestion.discard_action") });
  const cancelBtn = createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") });
  const submitBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("ingestion.confirm_single_action") });

  const formEl = /** @type {HTMLFormElement} */ (
    createEl("form", { id: "ingestion-review-form", novalidate: true }, [
      createEl("div", { className: "dialog-body stack" }, [
        headerMetaEl,
        warningsHostEl,
        errorAlert,
        createEl("div", { className: "field", style: { marginBlockEnd: "0" } }, [totalLabelEl, totalInputEl]),
        detailsHostEl,
        createEl("div", { className: "ingestion-split-header" }, [splitTitleEl, addLineBtn]),
        sumBarEl,
        linesHostEl,
      ]),
      createEl("div", { className: "dialog-footer" }, [discardBtn, cancelBtn, submitBtn]),
    ])
  );

  const dialogEl = /** @type {HTMLDialogElement} */ (
    createEl(
      "dialog",
      { id: "ingestion-review-drawer", className: "dialog-drawer ingestion-drawer", "aria-labelledby": "ingestion-drawer-title" },
      [createEl("div", { className: "dialog-header" }, [titleEl, closeBtn]), formEl],
    )
  );
  hostContainer.appendChild(dialogEl);
  const teardownDialog = setupDialog(dialogEl, { closeOnBackdrop: true });

  function showError(msg) {
    errorAlert.textContent = msg || "";
    errorAlert.hidden = !msg;
  }

  function activeCurrency() {
    return currentJob?.extracted_payload?.currency || currentContext?.base_currency || store?.getState?.()?.baseCurrency || "EUR";
  }

  function updateSumBarAndSubmit() {
    const lang = getLanguage();
    const cur = activeCurrency();
    const state = computeSplitSumState(totalAmountRaw, lines);
    const sumFmt = formatCurrency(centsToCanonicalStr(state.sumCents), cur, lang);
    const totalFmt = state.hasPositiveTotal ? formatCurrency(centsToCanonicalStr(state.totalCents), cur, lang) : "—";

    const badgeText = state.isBalanced
      ? t("ingestion.split_sum_balanced", { sum: sumFmt, total: totalFmt })
      : t("ingestion.split_sum_unbalanced", {
          sum: sumFmt,
          total: totalFmt,
          diff: state.diffCents === null ? "—" : formatCurrency(centsToCanonicalStr(state.diffCents), cur, lang),
        });

    setChildren(sumBarEl, [
      createEl("span", {
        className: state.isBalanced ? "badge badge-success num" : "badge badge-warning num",
        text: badgeText,
      }),
    ]);
    submitBtn.textContent = lines.length > 1
      ? t("ingestion.confirm_split_action", { count: lines.length })
      : t("ingestion.confirm_single_action");
  }

  function renderLines() {
    const lang = getLanguage();
    setChildren(
      linesHostEl,
      lines.map((line, index) =>
        buildSplitLineCard({
          line,
          index,
          totalLines: lines.length,
          job: currentJob,
          context: currentContext,
          lang,
          onAmountChange: (nextVal, prevVal) => {
            if (lines.length === 1 && (totalAmountRaw === "" || totalAmountRaw === prevVal)) {
              totalAmountRaw = nextVal;
              totalInputEl.value = totalAmountRaw;
            }
            showError("");
            updateSumBarAndSubmit();
          },
          onModeChange: () => renderLines(),
          onRemove: (idx) => {
            lines.splice(idx, 1);
            renderLines();
            updateSumBarAndSubmit();
          },
          onClearError: () => showError(""),
        }),
      ),
    );
  }

  function renderDrawerContent() {
    if (!currentJob) {
      return;
    }
    const scopeLabel = currentJob.scope_type === "apartment" ? t("ingestion.scope_apartment") : t("ingestion.scope_building");
    const tierKey = currentJob.parser_tier === "ai_ocr"
      ? "ingestion.tier_ai_ocr"
      : currentJob.parser_tier === "deterministic"
        ? "ingestion.tier_deterministic"
        : "ingestion.tier_manual";

    setChildren(headerMetaEl, [
      createEl("span", { className: "badge badge-neutral", text: currentJob.scope_label ? `${scopeLabel}: ${currentJob.scope_label}` : scopeLabel }),
      createEl("span", { className: currentJob.parser_tier === "ai_ocr" ? "badge badge-info" : "badge badge-neutral", text: t(tierKey) }),
      createEl("span", {
        className: currentJob.has_staged_file ? "badge badge-success" : "badge badge-neutral",
        text: currentJob.has_staged_file ? t("ingestion.staged_file_ready") : t("ingestion.staged_file_expired"),
      }),
    ]);

    const warnings = Array.isArray(currentJob.validation_warnings) ? currentJob.validation_warnings : [];
    setChildren(
      warningsHostEl,
      warnings.map((w) => createEl("div", { className: "alert alert-warning", text: w.message || w.code })),
    );

    totalInputEl.value = totalAmountRaw;
    totalInputEl.placeholder = t("ingestion.total_amount_placeholder");
    setChildren(detailsHostEl, [buildInvoiceDetailsSection(invoiceMeta)]);
    renderLines();
    updateSumBarAndSubmit();
  }

  totalInputEl.addEventListener("input", () => {
    const prev = totalAmountRaw;
    totalAmountRaw = totalInputEl.value;
    if (lines.length === 1 && (lines[0].amountRaw === "" || lines[0].amountRaw === prev)) {
      lines[0].amountRaw = totalAmountRaw;
      const singleAmtEl = /** @type {HTMLInputElement | null} */ (linesHostEl.querySelector('[data-line-amount-idx="0"]'));
      if (singleAmtEl) {
        singleAmtEl.value = totalAmountRaw;
      }
    }
    showError("");
    updateSumBarAndSubmit();
  });

  addLineBtn.addEventListener("click", () => {
    if (!currentJob) {
      return;
    }
    const lang = getLanguage();
    const sumState = computeSplitSumState(totalAmountRaw, lines);
    const remaining = sumState.diffCents !== null && sumState.diffCents > 0
      ? centsToCanonicalStr(sumState.diffCents)
      : null;
    lines.push(createInitialLine(currentJob, currentContext, lang, remaining));
    showError("");
    renderLines();
    updateSumBarAndSubmit();
  });

  discardBtn.addEventListener("click", () => {
    if (!currentJob) {
      return;
    }
    const confirmFn = globalThis.window?.confirm;
    if (typeof confirmFn === "function" && !confirmFn(t("ingestion.discard_confirm"))) {
      return;
    }
    withButtonLock(discardBtn, async () => {
      try {
        await discardIngestionJob(currentJob.job_id);
        closeDialog(dialogEl, "discarded");
        showToast(t("ingestion.discard_success"), { variant: "success" });
        currentOnDone?.();
      } catch (err) {
        showError(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"));
      }
    });
  });

  formEl.addEventListener("submit", (event) => {
    event.preventDefault();
    if (!currentJob) {
      return;
    }
    showError("");
    const result = validateAndBuildConfirmPayload({
      job: currentJob,
      totalAmountRaw,
      lines,
      invoiceMeta,
      currency: activeCurrency(),
      lang: getLanguage(),
    });
    if (!result.ok) {
      showError(result.errorMessage);
      if (result.focusTotal) {
        totalInputEl.focus();
      }
      return;
    }

    withButtonLock(submitBtn, async () => {
      try {
        await confirmIngestionJob(currentJob.job_id, result.payload);
        closeDialog(dialogEl, "confirmed");
        showToast(
          result.payload.lines.length > 1
            ? t("ingestion.confirm_split_success", { count: result.payload.lines.length })
            : t("ingestion.confirm_single_success"),
          { variant: "success" },
        );
        currentOnDone?.();
      } catch (err) {
        showError(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"));
      }
    });
  });

  return {
    open({ job, context, triggerBtn = null, onDone = null }) {
      if (destroyed || !job) {
        return;
      }
      currentJob = job;
      currentContext = context || null;
      currentOnDone = onDone;
      showError("");
      const lang = getLanguage();
      const payload = job.extracted_payload || {};
      const amtSeed = payload.amount ?? payload.total_amount ?? "";
      totalAmountRaw = amtSeed !== "" && amtSeed !== null && amtSeed !== undefined
        ? formatDecimalDisplay(amtSeed, lang, { decimals: 2 })
        : "";
      invoiceMeta = {
        provider_name: payload.provider_name || "",
        contract_number: payload.contract_number || "",
        payment_reference_code: payload.payment_reference_code || "",
        bill_date: payload.issue_date || "",
        due_date: payload.due_date || "",
        provider_paid_date: "",
        notes: payload.raw_notes || "",
      };
      lines = [createInitialLine(job, context, lang)];
      renderDrawerContent();
      openDialog(dialogEl, { closeOnBackdrop: true, returnFocusTo: triggerBtn });
    },
    rerenderLocale() {
      titleEl.textContent = t("ingestion.drawer_title");
      closeBtn.setAttribute("aria-label", t("actions.close"));
      totalLabelEl.textContent = t("ingestion.total_amount_label");
      splitTitleEl.textContent = t("ingestion.split_lines_title");
      addLineBtn.textContent = t("ingestion.add_split_line");
      discardBtn.textContent = t("ingestion.discard_action");
      cancelBtn.textContent = t("actions.cancel");
      if (!destroyed && dialogEl.open && currentJob) {
        renderDrawerContent();
      }
    },
    close() {
      closeDialog(dialogEl, "close");
    },
    destroy() {
      destroyed = true;
      closeDialog(dialogEl, "destroy");
      teardownDialog();
      dialogEl.remove();
    },
  };
}
