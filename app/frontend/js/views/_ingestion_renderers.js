/**
 * Koinohrista v2 — Bill Ingestion View Pure DOM Renderers (Vanilla ES6+).
 * Internal cohesive module imported by `./ingestion.js` (unidirectional DAG).
 */

import { formatLocalizedDate, formatLocalizedMonth, getLanguage, t } from "../core/i18n.js";
import { createEl, setChildren } from "../core/ui_primitives.js";
import { createTableWithViewToggle } from "../core/view_mode_toggle.js";
import { formatCurrency } from "../utils.js";

const QUOTA_BADGE_CLASSES = {
  ok: "badge badge-info num",
  warning: "badge badge-warning num",
  exhausted: "badge badge-danger num",
};

const TIER_LABEL_KEYS = {
  deterministic: "ingestion.tier_deterministic",
  ai_ocr: "ingestion.tier_ai_ocr",
  manual: "ingestion.tier_manual",
};

const SOURCE_LABEL_KEYS = {
  camera_ocr: "ingestion.source_camera_ocr",
  email_inbox: "ingestion.source_email_inbox",
  provider_api: "ingestion.source_provider_api",
};

/**
 * Render Zero-Dead-UI unavailable view when actor cannot upload in this scope.
 * @param {HTMLElement} root
 * @param {Record<string, any>} state
 * @param {(viewId: string) => void} [navigate]
 */
export function renderUnavailableIngestionView(root, state, navigate) {
  const lang = getLanguage();
  const periodLabel = `${formatLocalizedMonth(state.month, lang)} ${state.year}`;
  const navItems = Array.isArray(state.navigationItems) ? state.navigationItems : [];
  const hasDashboard = navItems.some((it) => it.id === "dashboard" || it.route === "#dashboard");

  setChildren(root, [
    createEl("div", { className: "stack" }, [
      createEl("section", { className: "view-toolbar", "data-guide-id": "ingestion-header" }, [
        createEl("div", {}, [
          createEl("h1", { text: t("ingestion.title") }),
          state.buildingName
            ? createEl("div", { className: "text-sm text-secondary", text: `${state.buildingName} · ${periodLabel}` })
            : null,
        ]),
      ]),
      createEl("section", { className: "card stack empty-state-card", "data-guide-id": "ingestion-unavailable" }, [
        createEl("h2", { text: t("ingestion.unavailable_title") }),
        createEl("p", { className: "text-secondary", text: t("ingestion.unavailable_desc") }),
        hasDashboard
          ? createEl("div", { className: "cluster", style: { justifyContent: "center" } }, [
              createEl("button", {
                type: "button",
                className: "btn btn-secondary",
                text: t("nav.dashboard"),
                onClick: () => navigate?.("dashboard"),
              }),
            ])
          : null,
      ]),
    ]),
  ]);
}

/**
 * Render the subtle AI OCR quota badge (`ok`, `warning`, `exhausted`) ONLY when `ai_ocr_enabled` is true.
 * Returns `null` when AI OCR is disabled (strict Zero Dead UI).
 *
 * @param {Record<string, any> | null | undefined} quota
 * @param {boolean} aiOcrEnabled
 * @returns {HTMLElement | null}
 */
export function renderQuotaBadge(quota, aiOcrEnabled) {
  if (!aiOcrEnabled || !quota) {
    return null;
  }
  const state = QUOTA_BADGE_CLASSES[quota.state] ? quota.state : "ok";
  const remaining = Math.max(0, Number(quota.remaining ?? quota.remaining_count ?? 0));
  const limit = Math.max(0, Number(quota.limit ?? quota.limit_count ?? 0));
  const labelKey =
    state === "exhausted"
      ? "ingestion.quota_badge_exhausted"
      : state === "warning"
        ? "ingestion.quota_badge_warning"
        : "ingestion.quota_badge_ok";

  return createEl("span", {
    className: QUOTA_BADGE_CLASSES[state],
    "data-quota-state": state,
    "data-guide-id": "ingestion-quota-badge",
    text: t(labelKey, { remaining, limit }),
  });
}

/**
 * Format byte size cleanly for user-facing compression notes.
 * @param {number} bytes
 * @returns {string}
 */
export function formatByteSize(bytes) {
  const val = Number(bytes);
  if (!Number.isFinite(val) || val <= 0) {
    return "0 KB";
  }
  if (val >= 1024 * 1024) {
    return `${(val / (1024 * 1024)).toFixed(1)} MB`;
  }
  return `${Math.max(1, Math.round(val / 1024))} KB`;
}

function buildPendingJobRow(job, { baseCurrency, lang, onReviewJob, onDiscardJob }) {
  const payload = job.extracted_payload || {};
  const title = payload.title || payload.provider_name || t("ingestion.unnamed_bill");
  const providerSubtitle =
    payload.provider_name && payload.title && payload.provider_name !== payload.title
      ? payload.provider_name
      : null;

  const warnings = Array.isArray(job.validation_warnings) ? job.validation_warnings : [];
  const metaBadges = [
    createEl("span", {
      className: job.has_staged_file ? "badge badge-success" : "badge badge-neutral",
      text: job.has_staged_file ? t("ingestion.staged_file_ready") : t("ingestion.staged_file_expired"),
    }),
  ];
  if (warnings.length > 0) {
    metaBadges.push(
      createEl("span", {
        className: "badge badge-warning num",
        text: t("ingestion.warnings_badge", { count: warnings.length }),
      }),
    );
  }
  if (payload.payment_reference_code) {
    metaBadges.push(
      createEl("span", {
        className: "badge badge-neutral mono",
        text: `${t("ingestion.reference_label")}: ${payload.payment_reference_code}`,
      }),
    );
  }

  const scopeTypeLabel =
    job.scope_type === "apartment" ? t("ingestion.scope_apartment") : t("ingestion.scope_building");
  const scopeText = job.scope_label ? `${scopeTypeLabel}: ${job.scope_label}` : scopeTypeLabel;

  const tierKey = TIER_LABEL_KEYS[job.parser_tier] || "ingestion.tier_manual";
  const sourceKey = SOURCE_LABEL_KEYS[job.source_type] || "ingestion.source_camera_ocr";
  const tierBadgeClass = job.parser_tier === "ai_ocr" ? "badge badge-info" : "badge badge-neutral";

  const rawAmount = payload.amount ?? payload.total_amount;
  const amountText =
    rawAmount !== null && rawAmount !== undefined && rawAmount !== ""
      ? formatCurrency(rawAmount, payload.currency || baseCurrency || "EUR", lang)
      : "—";

  const dateParts = [];
  if (payload.issue_date) {
    dateParts.push(`${t("ingestion.issue_date_label")}: ${formatLocalizedDate(payload.issue_date, lang)}`);
  }
  if (payload.due_date) {
    dateParts.push(`${t("ingestion.due_date_label")}: ${formatLocalizedDate(payload.due_date, lang)}`);
  }

  const reviewBtn = createEl("button", {
    type: "button",
    className: "btn btn-primary",
    text: t("ingestion.review_split_action"),
    onClick: (ev) => onReviewJob?.(job, ev.currentTarget),
  });
  const discardBtn = createEl("button", {
    type: "button",
    className: "btn btn-ghost",
    text: t("ingestion.discard_action"),
    onClick: (ev) => onDiscardJob?.(job, ev.currentTarget),
  });

  return createEl("tr", { "data-job-id": job.job_id }, [
    createEl("td", { "data-label": t("ingestion.col_bill") }, [
      createEl("div", { className: "stack", style: { gap: "var(--space-1)" } }, [
        createEl("strong", { text: title }),
        providerSubtitle ? createEl("span", { className: "text-xs text-secondary", text: providerSubtitle }) : null,
        createEl("div", { className: "cluster" }, metaBadges),
      ]),
    ]),
    createEl("td", { "data-label": t("ingestion.col_scope"), text: scopeText }),
    createEl("td", { "data-label": t("ingestion.col_tier") }, [
      createEl("div", { className: "stack", style: { gap: "var(--space-1)" } }, [
        createEl("span", { className: tierBadgeClass, text: t(tierKey) }),
        createEl("span", { className: "text-xs text-secondary", text: t(sourceKey) }),
      ]),
    ]),
    createEl("td", { "data-label": t("ingestion.col_amount") }, [
      createEl("strong", { className: "num", text: amountText }),
    ]),
    createEl("td", { "data-label": t("ingestion.col_dates") }, [
      dateParts.length > 0
        ? createEl("div", { className: "text-xs text-secondary", text: dateParts.join(" · ") })
        : createEl("span", { className: "text-muted", text: "—" }),
    ]),
    createEl("td", { "data-label": t("ingestion.col_actions") }, [
      createEl("div", { className: "cluster" }, [reviewBtn, discardBtn]),
    ]),
  ]);
}

/**
 * Render the `pending_review` queue into `hostEl` using responsive `.data-table` (Table-to-Card `<768px`).
 *
 * @param {HTMLElement} hostEl
 * @param {Array<Record<string, any>>} jobs
 * @param {{
 *   baseCurrency?: string,
 *   lang?: string,
 *   onReviewJob?: (job: Record<string, any>, triggerBtn: HTMLElement) => void,
 *   onDiscardJob?: (job: Record<string, any>, triggerBtn: HTMLElement) => void,
 * }} opts
 */
export function renderPendingJobsList(hostEl, jobs, { baseCurrency = "EUR", lang = "el", onReviewJob, onDiscardJob }) {
  if (!Array.isArray(jobs) || jobs.length === 0) {
    setChildren(hostEl, [
      createEl("p", { className: "text-secondary", text: t("ingestion.pending_empty") }),
    ]);
    return;
  }

  const cols = ["col_bill", "col_scope", "col_tier", "col_amount", "col_dates", "col_actions"];
  const headers = cols.map((colKey) => createEl("th", { scope: "col", text: t(`ingestion.${colKey}`) }));
  const rows = jobs.map((job) =>
    buildPendingJobRow(job, { baseCurrency, lang, onReviewJob, onDiscardJob }),
  );

  setChildren(hostEl, [
    createTableWithViewToggle({
      tableKey: "ingestion_pending",
      guideId: "ingestion-pending-density-toggle",
      tableEl: createEl("div", { className: "data-table-wrap" }, [
        createEl("table", { className: "data-table" }, [
          createEl("thead", {}, [createEl("tr", {}, headers)]),
          createEl("tbody", {}, rows),
        ]),
      ]),
    }),
  ]);
}

/**
 * Render the Upload & Camera Capture card (PDF untouched <=5MB; images resized via `<canvas>`).
 * @param {Record<string, any>} ctx
 * @param {Record<string, any>} opts
 */
export function buildIngestionUploadCard(
  ctx,
  { selectedTargetKey, isUploading, uploadStatusText, uploadErrorText, onSelectTarget, onFilesSelected },
) {
  const targets = Array.isArray(ctx.upload_targets) ? ctx.upload_targets : [];
  const scopeSelect = /** @type {HTMLSelectElement} */ (
    createEl(
      "select",
      {
        id: "ingestion-scope-select",
        disabled: isUploading || targets.length <= 1,
        onChange: (ev) => onSelectTarget?.(ev.target.value),
      },
      targets.map((tgt) => {
        const typeLabel = tgt.scope_type === "apartment" ? t("ingestion.scope_apartment") : t("ingestion.scope_building");
        return createEl("option", { value: `${tgt.scope_type}:${tgt.scope_uuid}`, text: `${typeLabel}: ${tgt.label}` });
      }),
    )
  );
  if (selectedTargetKey) {
    scopeSelect.value = selectedTargetKey;
  }

  const chooseBtn = createEl("button", {
    type: "button",
    className: "btn btn-primary",
    disabled: isUploading,
    text: t("ingestion.choose_file"),
    onClick: () => fileInput.click(),
  });
  const cameraBtn = createEl("button", {
    type: "button",
    className: "btn btn-secondary",
    "data-guide-id": "ingestion-camera-btn",
    disabled: isUploading,
    text: t("ingestion.take_photo"),
    onClick: () => cameraInput.click(),
  });

  const fileInput = /** @type {HTMLInputElement} */ (
    createEl("input", {
      type: "file",
      id: "ingestion-file-input",
      className: "sr-only",
      accept: "application/pdf,image/jpeg,image/png,image/webp,.pdf,.jpg,.jpeg,.png,.webp",
      onChange: (ev) => {
        onFilesSelected?.(ev.target.files, chooseBtn);
        ev.target.value = "";
      },
    })
  );
  const cameraInput = /** @type {HTMLInputElement} */ (
    createEl("input", {
      type: "file",
      id: "ingestion-camera-input",
      className: "sr-only",
      accept: "image/*",
      capture: "environment",
      onChange: (ev) => {
        onFilesSelected?.(ev.target.files, cameraBtn);
        ev.target.value = "";
      },
    })
  );

  const dropzoneEl = createEl(
    "div",
    {
      className: "ingestion-dropzone",
      onDragover: (ev) => {
        ev.preventDefault();
        dropzoneEl.setAttribute("data-drag-active", "true");
      },
      onDragleave: () => dropzoneEl.removeAttribute("data-drag-active"),
      onDrop: (ev) => {
        ev.preventDefault();
        dropzoneEl.removeAttribute("data-drag-active");
        onFilesSelected?.(ev.dataTransfer?.files, chooseBtn);
      },
    },
    [
      createEl("p", { className: "text-secondary", text: t("ingestion.dropzone_label") }),
      createEl("div", { className: "cluster", style: { justifyContent: "center" } }, [chooseBtn, cameraBtn]),
      fileInput,
      cameraInput,
    ],
  );

  const quotaExhaustedNote =
    ctx.ai_ocr_enabled && ctx.ocr_quota?.state === "exhausted"
      ? createEl("div", { className: "alert alert-info", text: t("ingestion.quota_exhausted_note") })
      : null;
  const offlineArchiveNote = !ctx.ai_ocr_enabled
    ? createEl("div", { className: "alert alert-info", text: t("ingestion.offline_archive_note") })
    : null;

  return createEl("section", { className: "card stack", "data-guide-id": "ingestion-upload-card" }, [
    createEl("div", { className: "card-header" }, [
      createEl("div", {}, [
        createEl("h2", { text: t("ingestion.upload_title") }),
        createEl("p", { className: "text-sm text-secondary", text: t("ingestion.upload_hint") }),
      ]),
    ]),
    targets.length > 0
      ? createEl("div", { className: "field", style: { marginBlockEnd: "0" } }, [
          createEl("label", { for: "ingestion-scope-select", text: t("ingestion.target_scope_label") }),
          scopeSelect,
        ])
      : null,
    dropzoneEl,
    uploadStatusText ? createEl("div", { className: "alert alert-info", role: "status", text: uploadStatusText }) : null,
    uploadErrorText ? createEl("div", { className: "alert alert-danger", role: "alert", text: uploadErrorText }) : null,
    quotaExhaustedNote,
    offlineArchiveNote,
  ]);
}

/**
 * Render an inline error alert with a Retry CTA.
 * @param {HTMLElement} hostEl
 * @param {string} msg
 * @param {() => void} onRetry
 */
export function renderIngestionError(hostEl, msg, onRetry) {
  setChildren(hostEl, [
    createEl("section", { className: "card stack empty-state-card" }, [
      createEl("div", { className: "alert alert-danger", role: "alert", text: msg }),
      createEl("div", { className: "cluster", style: { justifyContent: "center" } }, [
        createEl("button", { type: "button", className: "btn btn-primary", text: t("actions.retry"), onClick: onRetry }),
      ]),
    ]),
  ]);
}
