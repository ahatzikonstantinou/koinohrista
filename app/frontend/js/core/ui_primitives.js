/**
 * Koinohrista v2 — Pure Vanilla ES6+ UI Primitives Facade.
 * Implements the 8s Delayed-Commit Undo Toast (`Idempotency-Key` + `keepalive`
 * flush on `visibilitychange` / `pagehide`) and re-exports DOM, `<dialog>`,
 * Copy-Helper (`2s ✓`), and Web Share primitives from `./_ui_dom.js`.
 */

import { createEl, createInfoIconSvg } from "./_ui_dom.js";
import { apiRequest, generateIdempotencyKey } from "./api.js";
import { t } from "./i18n.js";

export {
  COPY_FEEDBACK_MS,
  bindCopyHelper,
  canWebShare,
  closeDialog,
  copyText,
  createEl,
  createInfoIconSvg,
  openDialog,
  renderSkeleton,
  setChildren,
  setupDialog,
  shareContent,
  showCopiedFeedback,
} from "./_ui_dom.js";

export function makeFieldHelp(helpId, title, description) {
  const paragraphs = Array.isArray(description) ? description : [description];
  const helpLabel = t("actions.field_help_label", { field: title });
  return [
    createEl("button", {
      type: "button", className: "field-help-btn", popovertarget: helpId,
      "aria-label": helpLabel, title: helpLabel,
    }, [createInfoIconSvg()]),
    createEl("div", {
      id: helpId, className: "field-help-popover", popover: "auto",
      role: "dialog", "aria-labelledby": `${helpId}-title`,
    }, [
      createEl("div", { className: "field-help-header" }, [
        createEl("h3", { id: `${helpId}-title`, text: title }),
        createEl("button", {
          type: "button", className: "btn btn-ghost btn-icon", popovertarget: helpId,
          popovertargetaction: "hide", "aria-label": t("actions.close"), text: "×",
        }),
      ]),
      ...paragraphs.map((text) => createEl("p", { text })),
    ]),
  ];
}

export const UNDO_DELAY_MS = 8000;

const activeUndoHandles = new Set();

/**
 * Ensure and return the `.toast-stack` host container.
 * @param {Document} [doc]
 * @returns {HTMLElement | null}
 */
export function getToastContainer(doc = globalThis.document) {
  if (!doc || !doc.body) {
    return null;
  }
  let stack = /** @type {HTMLElement | null} */ (doc.querySelector(".toast-stack"));
  if (!stack) {
    stack = createEl("div", { className: "toast-stack", "aria-live": "off" }, [], doc);
    doc.body.appendChild(stack);
  }
  return stack;
}

/**
 * Show a brief non-blocking informational or error toast.
 * @param {string} message
 * @param {{ variant?: "info" | "success" | "warning" | "danger", durationMs?: number, container?: HTMLElement | null, doc?: Document }} [options]
 */
export function showToast(message, options = {}) {
  const doc = options.doc || globalThis.document;
  const host = options.container ?? getToastContainer(doc);
  if (!host || !doc) {
    return () => {};
  }
  const durationMs = Number(options.durationMs ?? 3500);
  const closeBtn = createEl(
    "button",
    { type: "button", className: "btn btn-ghost", "aria-label": t("actions.close"), text: "×" },
    [],
    doc,
  );
  const toastEl = createEl(
    "div",
    {
      className: "undo-toast",
      role: options.variant === "danger" ? "alert" : "status",
      "aria-live": options.variant === "danger" ? "assertive" : "polite",
      dataset: { variant: options.variant || "info" },
    },
    [createEl("div", { className: "undo-toast-row" }, [createEl("span", { text: message }, [], doc), closeBtn], doc)],
    doc,
  );

  let removed = false;
  const dismiss = () => {
    if (!removed) {
      removed = true;
      toastEl.remove();
    }
  };
  closeBtn.addEventListener("click", dismiss);
  host.appendChild(toastEl);
  if (durationMs > 0) {
    setTimeout(dismiss, durationMs);
  }
  return dismiss;
}

function buildUndoToastNodes(doc, host, initialText) {
  if (!doc || !host) {
    return null;
  }
  const liveEl = createEl("span", { className: "sr-only", "aria-live": "polite" }, [], doc);
  const messageEl = createEl("span", { className: "undo-toast-message", text: initialText }, [], doc);
  const undoBtn = createEl(
    "button",
    { type: "button", className: "btn btn-secondary", "data-undo-action": "cancel", text: t("actions.undo") },
    [],
    doc,
  );
  const retryBtn = createEl(
    "button",
    { type: "button", className: "btn btn-primary", hidden: true, text: t("actions.retry") },
    [],
    doc,
  );
  const closeBtn = createEl(
    "button",
    { type: "button", className: "btn btn-ghost", hidden: true, "aria-label": t("actions.close"), text: "×" },
    [],
    doc,
  );
  const progressEl = createEl("div", { className: "undo-toast-progress", style: { transform: "scaleX(1)" } }, [], doc);
  const toastEl = createEl(
    "div",
    { className: "undo-toast", role: "status" },
    [
      liveEl,
      createEl(
        "div",
        { className: "undo-toast-row" },
        [messageEl, createEl("div", { className: "cluster" }, [undoBtn, retryBtn, closeBtn], doc)],
        doc,
      ),
      progressEl,
    ],
    doc,
  );
  host.appendChild(toastEl);
  liveEl.textContent = initialText;
  return { liveEl, messageEl, undoBtn, retryBtn, closeBtn, progressEl, toastEl };
}

/**
 * Schedule an 8-second delayed commit with `[Undo]` cancellation and automatic
 * `fetch(..., { keepalive: true })` flush with `Idempotency-Key` on
 * `visibilitychange` (`hidden`) and `pagehide`.
 *
 * @param {Record<string, any>} options
 */
export function scheduleUndoCommit(options) {
  const doc = options?.doc === undefined ? globalThis.document : options.doc;
  const win = options?.win === undefined ? globalThis.window : options.win;
  const host = options?.container ?? getToastContainer(doc);
  const delayMs = Math.max(1000, Number(options?.delayMs ?? UNDO_DELAY_MS));
  const idempotencyKey = options?.idempotencyKey || generateIdempotencyKey();

  const keys = {
    pending: options?.pendingMessageKey || "undo_toast.pending_message",
    cancelled: options?.cancelledMessageKey || "undo_toast.cancelled_message",
    flushing: options?.flushingMessageKey || "undo_toast.flushing_message",
    failed: options?.failedMessageKey || "undo_toast.commit_failed",
    success: options?.successMessageKey || "quick_payment.success_committed",
  };

  let status = "pending";
  let commitPromise = null;
  let commitTimer = null;
  let tickInterval = null;
  let removeTimer = null;
  const deadline = Date.now() + delayMs;

  const formatPending = (seconds) =>
    typeof options?.formatPendingMessage === "function"
      ? options.formatPendingMessage(seconds)
      : t(keys.pending, { ...(options?.messageParams || {}), seconds });

  const dom = buildUndoToastNodes(doc, host, formatPending(Math.ceil(delayMs / 1000)));

  function clearLifecycle() {
    if (commitTimer !== null) {
      clearTimeout(commitTimer);
      commitTimer = null;
    }
    if (tickInterval !== null) {
      clearInterval(tickInterval);
      tickInterval = null;
    }
    doc?.removeEventListener?.("visibilitychange", onVisibilityChange);
    win?.removeEventListener?.("pagehide", onPageHide);
  }

  function scheduleRemoval(ms = 2500) {
    if (!dom?.toastEl) {
      return;
    }
    if (removeTimer !== null) {
      clearTimeout(removeTimer);
    }
    removeTimer = setTimeout(() => dom.toastEl.remove(), ms);
  }

  function setStatusText(text) {
    if (dom) {
      dom.messageEl.textContent = text;
      dom.liveEl.textContent = text;
    }
  }

  function runCommit(keepalive) {
    if (typeof options?.commitFn === "function") {
      try {
        return Promise.resolve(options.commitFn({ idempotencyKey, keepalive }));
      } catch (err) {
        return Promise.reject(err);
      }
    }
    return apiRequest(options.endpoint, {
      method: options.method || "POST",
      body: options.body,
      headers: options.headers,
      idempotencyKey,
      keepalive,
      fetchImpl: options.fetchImpl,
    });
  }

  function flushCommit({ keepalive = true, reason = "manual" } = {}) {
    if (status === "cancelled") {
      return Promise.resolve(null);
    }
    if (status !== "pending" && commitPromise) {
      return commitPromise;
    }
    status = "committing";
    clearLifecycle();
    activeUndoHandles.delete(handle);

    if (dom) {
      dom.undoBtn.disabled = true;
      dom.undoBtn.hidden = true;
      dom.retryBtn.hidden = true;
      dom.closeBtn.hidden = true;
      dom.progressEl.hidden = true;
      dom.messageEl.textContent = t(keys.flushing);
    }

    commitPromise = runCommit(Boolean(keepalive))
      .then((result) => {
        status = "committed";
        setStatusText(t(keys.success));
        scheduleRemoval(2500);
        options?.onCommitted?.(result, { idempotencyKey, reason });
        return result;
      })
      .catch((error) => {
        status = "failed";
        setStatusText(error?.userMessage || t(keys.failed));
        if (dom) {
          dom.retryBtn.hidden = false;
          dom.closeBtn.hidden = false;
        }
        options?.onError?.(error, { idempotencyKey, reason });
        throw error;
      });
    return commitPromise;
  }

  function cancel() {
    if (status !== "pending") {
      return false;
    }
    status = "cancelled";
    clearLifecycle();
    activeUndoHandles.delete(handle);
    if (dom) {
      dom.undoBtn.hidden = true;
      dom.progressEl.hidden = true;
    }
    setStatusText(t(keys.cancelled));
    scheduleRemoval(2500);
    options?.onCancelled?.();
    return true;
  }

  function onVisibilityChange() {
    if (doc?.visibilityState === "hidden" && status === "pending") {
      flushCommit({ keepalive: true, reason: "visibilitychange" }).catch(() => {});
    }
  }

  function onPageHide() {
    if (status === "pending") {
      flushCommit({ keepalive: true, reason: "pagehide" }).catch(() => {});
    }
  }

  const handle = {
    idempotencyKey,
    cancel,
    flushNow: () => flushCommit({ keepalive: true, reason: "manual" }),
    getStatus: () => status,
  };

  activeUndoHandles.add(handle);
  doc?.addEventListener?.("visibilitychange", onVisibilityChange);
  win?.addEventListener?.("pagehide", onPageHide);

  dom?.undoBtn.addEventListener("click", () => cancel());
  dom?.retryBtn.addEventListener("click", () => {
    if (status === "failed") {
      status = "pending";
      commitPromise = null;
      flushCommit({ keepalive: false, reason: "retry" }).catch(() => {});
    }
  });
  dom?.closeBtn.addEventListener("click", () => {
    if (removeTimer !== null) {
      clearTimeout(removeTimer);
    }
    dom.toastEl.remove();
  });

  tickInterval = setInterval(() => {
    if (status !== "pending" || !dom) {
      return;
    }
    const remainingMs = Math.max(0, deadline - Date.now());
    dom.messageEl.textContent = formatPending(Math.max(1, Math.ceil(remainingMs / 1000)));
    dom.progressEl.style.transform = `scaleX(${Math.max(0, Math.min(1, remainingMs / delayMs)).toFixed(3)})`;
  }, 250);

  commitTimer = setTimeout(() => {
    flushCommit({ keepalive: false, reason: "timeout" }).catch(() => {});
  }, delayMs);

  return handle;
}

/**
 * Flush all currently pending Undo commits immediately with `keepalive: true`.
 */
export function flushPendingUndoCommits() {
  return Promise.allSettled(Array.from(activeUndoHandles, (h) => h.flushNow()));
}

/**
 * Return the count of currently pending delayed-commit Undo operations.
 * @returns {number}
 */
export function getPendingUndoCount() {
  return activeUndoHandles.size;
}
