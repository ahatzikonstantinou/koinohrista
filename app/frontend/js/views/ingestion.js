/**
 * Koinohrista v2 — Lazy Bill Ingestion, Connected Supply Accounts & OCR Queue View (Vanilla ES6+).
 * Client-side `<canvas>` resize (<=1200px, JPEG 0.82) STRICTLY for images (`jpeg`/`png`/`webp`),
 * `.pdf` untouched (<=5 MB), Zero Dead UI quota badge, Connected Supply Accounts, and `pending_review` queue.
 */

import {
  ApiError,
  discardIngestionJob,
  fetchIngestionContext,
  fetchPendingIngestionJobs,
  fetchSupplyAccounts,
  uploadIngestionBill,
  withButtonLock,
} from "../core/api.js";
import { formatLocalizedMonth, getLanguage, onLanguageChange, t } from "../core/i18n.js";
import { createEl, renderSkeleton, setChildren, showToast } from "../core/ui_primitives.js";
import { formatDecimalDisplay } from "../utils.js";
import {
  buildIngestionUploadCard,
  formatByteSize,
  renderIngestionError,
  renderPendingJobsList,
  renderQuotaBadge,
  renderUnavailableIngestionView,
} from "./_ingestion_renderers.js";
import {
  buildSupplyAccountsSection,
  handleDeleteSupplyAccount,
  handleSyncSupplyAccount,
  handleUnpauseSupplyAccount,
} from "./_ingestion_supply_accounts.js";
import { createSupplyAccountModalController } from "./_ingestion_supply_modal.js";

export const MAX_UPLOAD_BYTES = 5 * 1024 * 1024;
export const MAX_IMAGE_DIMENSION = 1200;
export const JPEG_QUALITY = 0.82;

const RESIZABLE_IMAGE_MIMES = new Set(["image/jpeg", "image/png", "image/webp"]);
const IMAGE_EXT_RE = /\.(?:jpe?g|png|webp)$/i;
const PDF_EXT_RE = /\.pdf$/i;

export function isPdfFile(file) {
  if (!file) return false;
  const mime = String(file.type || "").toLowerCase();
  if (mime === "application/pdf") return true;
  const name = "name" in file ? String(file.name || "") : "";
  return !mime && PDF_EXT_RE.test(name);
}

export function isResizableImageFile(file) {
  if (!file) return false;
  const mime = String(file.type || "").toLowerCase();
  if (RESIZABLE_IMAGE_MIMES.has(mime)) return true;
  const name = "name" in file ? String(file.name || "") : "";
  return (!mime || mime.startsWith("image/")) && IMAGE_EXT_RE.test(name);
}

function toJpegFilename(originalName) {
  const base = String(originalName || "bill").trim().replace(/\.[^.]+$/, "");
  return `${base || "bill"}.jpg`;
}

async function decodeImageSource(file) {
  if (typeof globalThis.createImageBitmap === "function") {
    try {
      const bitmap = await globalThis.createImageBitmap(file);
      return { source: bitmap, width: bitmap.width, height: bitmap.height, release: () => bitmap.close?.() };
    } catch {
      // Fall back to HTMLImageElement + Object URL below.
    }
  }
  const urlApi = globalThis.URL;
  const ImageCtor = globalThis.Image;
  if (!urlApi || typeof urlApi.createObjectURL !== "function" || typeof ImageCtor !== "function") {
    throw new Error(t("ingestion.error_canvas_failed"));
  }
  const objectUrl = urlApi.createObjectURL(file);
  try {
    const img = await new Promise((resolve, reject) => {
      const el = new ImageCtor();
      el.onload = () => resolve(el);
      el.onerror = () => reject(new Error(t("ingestion.error_canvas_failed")));
      el.src = objectUrl;
    });
    return { source: img, width: img.naturalWidth || img.width, height: img.naturalHeight || img.height, release: () => { } };
  } finally {
    urlApi.revokeObjectURL?.(objectUrl);
  }
}

export async function resizeImageWithCanvas(file, options = {}) {
  const doc = options.doc ?? globalThis.document;
  const maxDim = Number(options.maxDimension ?? MAX_IMAGE_DIMENSION);
  const quality = Number(options.quality ?? JPEG_QUALITY);
  const decoded = await decodeImageSource(file);
  try {
    const origW = Math.max(1, Number(decoded.width) || 1);
    const origH = Math.max(1, Number(decoded.height) || 1);
    const longest = Math.max(origW, origH);
    const scale = longest > maxDim ? maxDim / longest : 1;
    const targetW = Math.max(1, Math.round(origW * scale));
    const targetH = Math.max(1, Math.round(origH * scale));

    const canvas = /** @type {HTMLCanvasElement} */ (doc.createElement("canvas"));
    canvas.width = targetW;
    canvas.height = targetH;
    const ctx = canvas.getContext("2d");
    if (!ctx) throw new Error(t("ingestion.error_canvas_failed"));

    ctx.fillStyle = "#FFFFFF";
    ctx.fillRect(0, 0, targetW, targetH);
    ctx.drawImage(decoded.source, 0, 0, targetW, targetH);

    const blob = await new Promise((resolve, reject) => {
      canvas.toBlob(
        (res) => (res ? resolve(res) : reject(new Error(t("ingestion.error_canvas_failed")))),
        "image/jpeg",
        quality,
      );
    });
    const outName = toJpegFilename(file.name);
    return typeof globalThis.File === "function" ? new globalThis.File([blob], outName, { type: "image/jpeg" }) : blob;
  } finally {
    decoded.release?.();
  }
}

export async function prepareIngestionFile(file, options = {}) {
  const maxBytes = Number(options.maxBytes ?? MAX_UPLOAD_BYTES);
  if (isPdfFile(file)) {
    if (file.size > maxBytes) throw new Error(t("ingestion.error_file_too_large"));
    return {
      fileToUpload: file,
      filename: file.name || "bill.pdf",
      wasResized: false,
      originalSize: file.size,
      finalSize: file.size,
    };
  }
  if (isResizableImageFile(file)) {
    const resized = await resizeImageWithCanvas(file, options);
    if (resized.size > maxBytes) throw new Error(t("ingestion.error_file_too_large"));
    return {
      fileToUpload: resized,
      filename: toJpegFilename(file.name),
      wasResized: true,
      originalSize: file.size,
      finalSize: resized.size,
    };
  }
  throw new Error(t("ingestion.error_unsupported_type"));
}

function mapUploadError(err) {
  if (err instanceof ApiError) {
    if (err.status === 409) return t("ingestion.error_duplicate_file");
    if (err.status === 413) return t("ingestion.error_file_too_large");
    if (err.status === 415) return t("ingestion.error_unsupported_type");
    return err.userMessage;
  }
  return err instanceof Error && err.message ? err.message : t("errors.unknown_error");
}

function quotaOutToBadgeVm(quotaOut, prevQuota) {
  if (!quotaOut) return prevQuota;
  const remaining = Math.max(0, Number(quotaOut.remaining_count ?? 0));
  const limit = Math.max(0, Number(quotaOut.limit_count ?? prevQuota?.limit ?? 0));
  const used = Math.max(0, Number(quotaOut.used_count ?? 0));
  const state = remaining <= 0 ? "exhausted" : remaining <= 3 ? "warning" : "ok";
  return { ...(prevQuota || {}), remaining, limit, used, state, year: quotaOut.year ?? prevQuota?.year, month: quotaOut.month ?? prevQuota?.month };
}

/**
 * Mount the lazy Bill Ingestion, Supply Accounts & OCR Queue View inside `root`.
 * @param {{ root: HTMLElement, store: any, navigate?: (viewId: string) => void, openReviewDrawer?: (opts: any) => void }} ctx
 * @returns {Promise<() => void>}
 */
export async function mount({ root, store, navigate, openReviewDrawer }) {
  let unmounted = false;
  let activeController = null;
  let activeTab = "upload";
  let currentCtx = null;
  let pendingJobs = [];
  let supplyAccounts = [];
  let selectedTargetKey = "";
  let uploadStatusText = "";
  let uploadErrorText = "";
  let isUploading = false;

  const mainHost = createEl("div", { className: "stack" });
  const dialogHost = createEl("div", {});
  setChildren(root, [mainHost, dialogHost]);

  let fallbackDrawerCtrl = null;
  const supplyModalCtrl = createSupplyAccountModalController({ hostContainer: dialogHost });

  function openJobReview(job, triggerBtn) {
    const detail = { job, context: currentCtx, hostContainer: dialogHost, triggerBtn, onDone: () => loadData() };
    if (typeof openReviewDrawer === "function") {
      openReviewDrawer(detail);
      return;
    }
    const ev = new globalThis.CustomEvent("ingestionReviewRequested", { cancelable: true, detail });
    const notHandled = globalThis.window ? globalThis.window.dispatchEvent(ev) : true;
    if (notHandled) {
      import("./_ingestion_drawer.js")
        .then((mod) => {
          if (unmounted) return;
          if (!fallbackDrawerCtrl) {
            fallbackDrawerCtrl = mod.createIngestionDrawerController({ hostContainer: dialogHost, store });
          }
          fallbackDrawerCtrl.open(detail);
        })
        .catch(() => showToast(t("ingestion.review_drawer_pending_notice"), { variant: "info" }));
    }
  }

  async function handleDiscardJob(job, triggerBtn) {
    const confirmFn = globalThis.window?.confirm;
    if (typeof confirmFn === "function" && !confirmFn(t("ingestion.discard_confirm"))) return;
    await withButtonLock(triggerBtn, async () => {
      try {
        await discardIngestionJob(job.job_id);
        showToast(t("ingestion.discard_success"), { variant: "success" });
        await loadData();
      } catch (err) {
        showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), { variant: "danger" });
      }
    });
  }

  async function handleSelectedFiles(fileList, lockBtn = null) {
    const file = fileList?.[0];
    if (!file || isUploading || !currentCtx?.can_upload) return;
    const targets = Array.isArray(currentCtx.upload_targets) ? currentCtx.upload_targets : [];
    const selectedTarget =
      targets.find((tgt) => `${tgt.scope_type}:${tgt.scope_uuid}` === selectedTargetKey) || targets[0];
    if (!selectedTarget) return;

    isUploading = true;
    uploadErrorText = "";
    uploadStatusText = isResizableImageFile(file) ? t("ingestion.resizing_image") : t("ingestion.uploading");
    renderView();

    await withButtonLock(lockBtn, async () => {
      try {
        const prepared = await prepareIngestionFile(file);
        if (unmounted) return;
        uploadStatusText = t("ingestion.uploading");
        renderView();

        const formData = new FormData();
        formData.append("file", prepared.fileToUpload, prepared.filename);
        formData.append("scope_type", selectedTarget.scope_type);
        formData.append("scope_uuid", selectedTarget.scope_uuid);
        formData.append("source_type", "camera_ocr");

        const result = await uploadIngestionBill(formData);
        if (unmounted) return;
        if (currentCtx.ai_ocr_enabled && result?.quota_status) {
          currentCtx = { ...currentCtx, ocr_quota: quotaOutToBadgeVm(result.quota_status, currentCtx.ocr_quota) };
        }
        uploadStatusText = prepared.wasResized
          ? t("ingestion.upload_resized_note", {
            before: formatByteSize(prepared.originalSize),
            after: formatByteSize(prepared.finalSize),
          })
          : "";
        showToast(t("ingestion.upload_success"), { variant: "success" });
        await loadData({ keepUploadStatus: true });
      } catch (err) {
        if (!unmounted) {
          uploadStatusText = "";
          uploadErrorText = mapUploadError(err);
          renderView();
        }
      } finally {
        isUploading = false;
        if (!unmounted) renderView();
      }
    });
  }

  function renderView() {
    if (unmounted || !currentCtx) return;
    if (!currentCtx.can_upload) {
      renderUnavailableIngestionView(mainHost, store.getState(), navigate);
      return;
    }
    if (!selectedTargetKey && currentCtx.default_scope_type && currentCtx.default_scope_uuid) {
      selectedTargetKey = `${currentCtx.default_scope_type}:${currentCtx.default_scope_uuid}`;
    }

    const lang = getLanguage();
    const periodLabel = `${formatLocalizedMonth(currentCtx.month, lang)} ${currentCtx.year}`;
    const quotaBadgeEl = renderQuotaBadge(currentCtx.ocr_quota, currentCtx.ai_ocr_enabled);
    const refreshBtn = createEl("button", {
      type: "button",
      className: "btn btn-ghost",
      text: t("ingestion.refresh_action"),
      onClick: (ev) => withButtonLock(ev.currentTarget, () => loadData()),
    });

    const toolbar = createEl("section", { className: "page-header", "data-guide-id": "ingestion-header" }, [
      createEl("div", { className: "page-header-main" }, [
        createEl("h1", { text: t("ingestion.title") }),
        createEl("div", { className: "cluster text-sm text-secondary" }, [
          createEl("span", { text: `${currentCtx.building_name} · ${periodLabel}` }),
          quotaBadgeEl,
        ]),
        createEl("p", { className: "text-sm text-secondary", text: t("ingestion.subtitle") }),
      ]),
      createEl("div", { className: "page-header-actions" }, [refreshBtn]),
    ]);

    const uploadCard = buildIngestionUploadCard(currentCtx, {
      selectedTargetKey,
      isUploading,
      uploadStatusText,
      uploadErrorText,
      onSelectTarget: (val) => { selectedTargetKey = val; },
      onFilesSelected: (files, lockBtn) => handleSelectedFiles(files, lockBtn),
    });

    const pendingHost = createEl("div", { className: "stack" });
    renderPendingJobsList(pendingHost, pendingJobs, {
      baseCurrency: currentCtx.base_currency || "EUR",
      lang,
      onReviewJob: openJobReview,
      onDiscardJob: handleDiscardJob,
    });

    const pendingSection = createEl("section", { className: "card stack", "data-guide-id": "ingestion-pending-list" }, [
      createEl("div", { className: "card-header" }, [
        createEl("h2", { text: t("ingestion.pending_title") }),
        createEl("span", {
          className: pendingJobs.length > 0 ? "badge badge-warning num" : "badge badge-success num",
          text: formatDecimalDisplay(pendingJobs.length, lang, { decimals: 0 }),
        }),
      ]),
      pendingHost,
    ]);

    const supplySection = buildSupplyAccountsSection(supplyAccounts, {
      lang,
      onAdd: (btn) => supplyModalCtrl.open({ context: currentCtx, triggerBtn: btn, onCreated: () => loadData() }),
      onSync: (acc, btn) => handleSyncSupplyAccount(acc, btn, () => loadData()),
      onUnpause: (acc, btn) => handleUnpauseSupplyAccount(acc, btn, () => loadData()),
      onDelete: (acc, btn) => handleDeleteSupplyAccount(acc, btn, () => loadData()),
    });

    const tabSpecs = [
      { id: "upload", label: t("ingestion.upload_title") },
      { id: "pending", label: `${t("ingestion.pending_title")} (${pendingJobs.length})` },
      { id: "supplies", label: `${t("ingestion.supply_title")} (${supplyAccounts.length})` },
    ];
    if (!tabSpecs.some((tb) => tb.id === activeTab)) {
      activeTab = "upload";
    }
    const tabBar = createEl(
      "div",
      { className: "page-tabs", role: "tablist", "data-guide-id": "ingestion-tabs" },
      tabSpecs.map((tb) => {
        const isSelected = tb.id === activeTab;
        return createEl("button", {
          type: "button",
          role: "tab",
          className: "page-tab",
          "aria-selected": String(isSelected),
          text: tb.label,
          onClick: () => {
            if (activeTab === tb.id) return;
            activeTab = tb.id;
            renderView();
          },
        });
      }),
    );

    const activePanel =
      activeTab === "pending"
        ? pendingSection
        : activeTab === "supplies"
          ? supplySection
          : uploadCard;

    setChildren(mainHost, [toolbar, tabBar, activePanel]);
  }

  function renderError(err) {
    const msg = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
    renderIngestionError(mainHost, msg, () => loadData());
  }

  async function loadData({ keepUploadStatus = false } = {}) {
    if (unmounted) return;
    const { buildingUuid } = store.getState();
    if (!buildingUuid) return;
    const { year, month } = store.getPeriod();
    if (!keepUploadStatus) uploadStatusText = "";
    uploadErrorText = "";

    activeController?.abort();
    const controller = new AbortController();
    activeController = controller;
    renderSkeleton(mainHost, 3, "card");

    try {
      const ctx = await fetchIngestionContext({ buildingUuid, year, month }, { signal: controller.signal });
      if (unmounted || controller.signal.aborted) return;
      currentCtx = ctx;
      if (ctx.can_upload) {
        const [pendingResp, accountsResp] = await Promise.all([
          fetchPendingIngestionJobs({ buildingUuid }, { signal: controller.signal }),
          fetchSupplyAccounts({ buildingId: buildingUuid }, { signal: controller.signal }),
        ]);
        if (unmounted || controller.signal.aborted) return;
        pendingJobs = Array.isArray(pendingResp?.items) ? pendingResp.items : [];
        supplyAccounts = Array.isArray(accountsResp?.items) ? accountsResp.items : [];
      } else {
        pendingJobs = [];
        supplyAccounts = [];
      }
      renderView();
    } catch (err) {
      if (unmounted || (err instanceof ApiError && (err.isAborted || err.isAuthError))) return;
      renderError(err);
    }
  }

  const unsubPeriod = store.on("periodChanged", () => loadData());
  const unsubLanguage = onLanguageChange(() => {
    fallbackDrawerCtrl?.rerenderLocale();
    supplyModalCtrl.rerenderLocale();
    renderView();
  });

  await loadData();

  return () => {
    unmounted = true;
    activeController?.abort();
    unsubPeriod();
    unsubLanguage();
    fallbackDrawerCtrl?.destroy();
    supplyModalCtrl.destroy();
  };
}

export default mount;