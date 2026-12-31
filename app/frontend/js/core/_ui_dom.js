/**
 * Koinohrista v2 — Pure Vanilla ES6+ DOM, Dialog, Clipboard & Web Share Helpers.
 * Internal cohesive module re-exported by `./ui_primitives.js` (unidirectional DAG).
 */

import { t } from "./i18n.js";

export const COPY_FEEDBACK_MS = 2000;

const COPY_TIMERS = new WeakMap();
const DIALOG_CLEANUPS = new WeakMap();
const DIALOG_FOCUS_RETURNS = new WeakMap();

/* --------------------------------------------------------------------------
   1. XSS-Safe DOM Builders & Skeleton Loaders
   -------------------------------------------------------------------------- */

/**
 * Create an HTML element safely using DOM APIs (zero HTML string injection).
 * @param {string} tag
 * @param {Record<string, any>} [attrs]
 * @param {Array<Node | string | number | null | undefined | false> | Node | string} [children]
 * @param {Document} [doc]
 * @returns {HTMLElement}
 */
export function createEl(tag, attrs = {}, children = [], doc = globalThis.document) {
  const el = doc.createElement(tag);
  if (attrs && typeof attrs === "object") {
    for (const [key, value] of Object.entries(attrs)) {
      if (value === null || value === undefined || value === false) {
        continue;
      }
      if (key === "className") {
        el.className = String(value);
      } else if (key === "text") {
        el.textContent = String(value);
      } else if (key === "dataset" && typeof value === "object") {
        for (const [dKey, dVal] of Object.entries(value)) {
          if (dVal !== null && dVal !== undefined) {
            el.dataset[dKey] = String(dVal);
          }
        }
      } else if (key === "style" && typeof value === "object") {
        Object.assign(el.style, value);
      } else if (key.startsWith("on") && typeof value === "function") {
        el.addEventListener(key.slice(2).toLowerCase(), value);
      } else if (value === true) {
        el.setAttribute(key, "");
      } else {
        el.setAttribute(key, String(value));
      }
    }
  }
  const items = Array.isArray(children) ? children : [children];
  for (const child of items) {
    if (child !== null && child !== undefined && child !== false) {
      el.appendChild(
        typeof child === "string" || typeof child === "number"
          ? doc.createTextNode(String(child))
          : child,
      );
    }
  }
  return el;
}

/**
 * Replace children of a DOM container safely.
 * @param {Element | null} container
 * @param {Array<Node | string | number | null | undefined | false>} [children]
 */
export function setChildren(container, children = []) {
  if (!container) {
    return;
  }
  const doc = container.ownerDocument || globalThis.document;
  const nodes = children
    .filter((child) => child !== null && child !== undefined && child !== false)
    .map((child) =>
      typeof child === "string" || typeof child === "number"
        ? doc.createTextNode(String(child))
        : child,
    );
  if (typeof container.replaceChildren === "function") {
    container.replaceChildren(...nodes);
  } else {
    container.textContent = "";
    nodes.forEach((n) => container.appendChild(n));
  }
}

/**
 * Render skeleton placeholder cards or lines into `container` while loading.
 * @param {Element | null} container
 * @param {number} [count=3]
 * @param {"card" | "line"} [variant="card"]
 */
export function renderSkeleton(container, count = 3, variant = "card") {
  if (!container) {
    return;
  }
  const doc = container.ownerDocument || globalThis.document;
  const cls = variant === "line" ? "skeleton skeleton-line" : "skeleton skeleton-card";
  const nodes = Array.from({ length: count }, () =>
    createEl("div", { className: cls, "aria-hidden": "true" }, [], doc),
  );
  setChildren(container, nodes);
}

/* --------------------------------------------------------------------------
   2. Native <dialog> Modal & Side Drawer Helpers
   -------------------------------------------------------------------------- */

/**
 * Bind backdrop dismissal, `[data-dialog-close]` buttons, and focus restoration
 * onto a native `<dialog>` modal or `.dialog-drawer`.
 *
 * @param {HTMLDialogElement | null} dialog
 * @param {{ closeOnBackdrop?: boolean, onClose?: (returnValue: string) => void }} [options]
 * @returns {() => void}
 */
export function setupDialog(dialog, options = {}) {
  if (!dialog) {
    return () => {};
  }
  DIALOG_CLEANUPS.get(dialog)?.();
  const closeOnBackdrop = options.closeOnBackdrop !== false;

  const onClick = (event) => {
    const closeTrigger = event.target?.closest?.("[data-dialog-close]");
    if (closeTrigger && dialog.contains(closeTrigger)) {
      closeDialog(dialog, "cancel");
      return;
    }
    if (closeOnBackdrop && event.target === dialog && (event.clientX !== 0 || event.clientY !== 0)) {
      const rect = dialog.getBoundingClientRect();
      const inside =
        event.clientX >= rect.left &&
        event.clientX <= rect.right &&
        event.clientY >= rect.top &&
        event.clientY <= rect.bottom;
      if (!inside) {
        closeDialog(dialog, "cancel");
      }
    }
  };

  const onClose = () => {
    const returnTarget = DIALOG_FOCUS_RETURNS.get(dialog);
    DIALOG_FOCUS_RETURNS.delete(dialog);
    if (returnTarget?.isConnected && typeof returnTarget.focus === "function") {
      returnTarget.focus();
    }
    options.onClose?.(dialog.returnValue || "");
  };

  dialog.addEventListener("click", onClick);
  dialog.addEventListener("close", onClose);
  const cleanup = () => {
    dialog.removeEventListener("click", onClick);
    dialog.removeEventListener("close", onClose);
    DIALOG_CLEANUPS.delete(dialog);
  };
  DIALOG_CLEANUPS.set(dialog, cleanup);
  return cleanup;
}

/**
 * Open a native `<dialog>` modal or `.dialog-drawer`, capturing focus origin.
 * @param {HTMLDialogElement | null} dialog
 * @param {{ returnFocusTo?: HTMLElement | null, closeOnBackdrop?: boolean, onClose?: (rv: string) => void }} [options]
 */
export function openDialog(dialog, options = {}) {
  if (!dialog) {
    return;
  }
  if (!DIALOG_CLEANUPS.has(dialog)) {
    setupDialog(dialog, options);
  }
  const focusOrigin =
    options.returnFocusTo ??
    /** @type {HTMLElement | null} */ (dialog.ownerDocument?.activeElement ?? null);
  if (focusOrigin) {
    DIALOG_FOCUS_RETURNS.set(dialog, focusOrigin);
  }
  if (!dialog.open) {
    if (typeof dialog.showModal === "function") {
      dialog.showModal();
    } else {
      dialog.setAttribute("open", "");
    }
  }
}

/**
 * Close a native `<dialog>` safely.
 * @param {HTMLDialogElement | null} dialog
 * @param {string} [returnValue=""]
 */
export function closeDialog(dialog, returnValue = "") {
  if (!dialog || !dialog.open) {
    return;
  }
  if (typeof dialog.close === "function") {
    dialog.close(returnValue);
  } else {
    dialog.removeAttribute("open");
  }
}

/* --------------------------------------------------------------------------
   3. Copy-Helper (2s ✓) & Web Share Helper
   -------------------------------------------------------------------------- */

/**
 * Copy text using `navigator.clipboard.writeText` with off-screen `<textarea>`
 * fallback for non-HTTPS local LAN deployments.
 *
 * @param {string} text
 * @param {{ nav?: Navigator, doc?: Document }} [env]
 * @returns {Promise<boolean>}
 */
export async function copyText(text, env = {}) {
  const value = String(text ?? "");
  if (!value) {
    return false;
  }
  const nav = env.nav ?? globalThis.navigator;
  const doc = env.doc ?? globalThis.document;

  if (nav?.clipboard && typeof nav.clipboard.writeText === "function") {
    try {
      await nav.clipboard.writeText(value);
      return true;
    } catch {
      // Fall through to execCommand fallback.
    }
  }
  if (!doc?.body) {
    return false;
  }
  const area = createEl(
    "textarea",
    { readonly: true, style: { position: "fixed", opacity: "0", pointerEvents: "none" } },
    [],
    doc,
  );
  area.value = value;
  doc.body.appendChild(area);
  area.select();
  let copied = false;
  try {
    copied = typeof doc.execCommand === "function" ? Boolean(doc.execCommand("copy")) : false;
  } catch {
    copied = false;
  } finally {
    area.remove();
  }
  return copied;
}

/**
 * Show green `data-copied="true"` and `✓ <copied>` feedback on a button for 2 seconds.
 * @param {HTMLElement | null} button
 * @param {{ durationMs?: number, statusEl?: HTMLElement | null }} [options]
 */
export function showCopiedFeedback(button, options = {}) {
  if (!button) {
    return;
  }
  const durationMs = Number(options.durationMs ?? COPY_FEEDBACK_MS);
  const targetEl =
    options.statusEl ||
    /** @type {HTMLElement | null} */ (button.querySelector?.(".copy-helper-status")) ||
    button;

  const existing = COPY_TIMERS.get(button);
  if (existing) {
    clearTimeout(existing.timerId);
  } else {
    button.dataset.originalCopyText = targetEl.textContent ?? "";
  }

  button.setAttribute("data-copied", "true");
  targetEl.textContent = `✓ ${t("actions.copied")}`;

  const timerId = setTimeout(() => {
    button.removeAttribute("data-copied");
    if (button.dataset.originalCopyText !== undefined) {
      targetEl.textContent = button.dataset.originalCopyText;
      delete button.dataset.originalCopyText;
    }
    COPY_TIMERS.delete(button);
  }, durationMs);
  COPY_TIMERS.set(button, { timerId, targetEl });
}

/**
 * Bind a 1-tap Copy-Helper click handler onto `button`.
 * @param {HTMLElement | null} button
 * @param {string | (() => string)} valueOrGetter
 * @param {{ durationMs?: number, statusEl?: HTMLElement | null, onCopy?: (ok: boolean) => void }} [options]
 * @returns {() => void}
 */
export function bindCopyHelper(button, valueOrGetter, options = {}) {
  if (!button) {
    return () => {};
  }
  const onClick = async () => {
    const raw = typeof valueOrGetter === "function" ? valueOrGetter() : valueOrGetter;
    const ok = await copyText(raw);
    if (ok) {
      showCopiedFeedback(button, options);
    }
    options.onCopy?.(ok);
  };
  button.addEventListener("click", onClick);
  return () => button.removeEventListener("click", onClick);
}

/**
 * Check whether the browser supports native Web Share (`navigator.share`).
 * @param {ShareData | null} [shareData]
 * @param {Navigator} [nav]
 * @returns {boolean}
 */
export function canWebShare(shareData = null, nav = globalThis.navigator) {
  if (!nav || typeof nav.share !== "function") {
    return false;
  }
  if (shareData && typeof nav.canShare === "function") {
    try {
      return Boolean(nav.canShare(shareData));
    } catch {
      return false;
    }
  }
  return true;
}

/**
 * Trigger `navigator.share` or fall back cleanly to copying share text/URL.
 * @param {{ title?: string, text?: string, url?: string }} shareData
 * @param {{ fallbackText?: string | null, feedbackButton?: HTMLElement | null, nav?: Navigator, doc?: Document }} [options]
 */
export async function shareContent(shareData, options = {}) {
  const nav = options.nav ?? globalThis.navigator;
  if (canWebShare(shareData, nav)) {
    try {
      await nav.share(shareData);
      return { shared: true, cancelled: false, copiedFallback: false };
    } catch (err) {
      if (err && typeof err === "object" && "name" in err && err.name === "AbortError") {
        return { shared: false, cancelled: true, copiedFallback: false };
      }
    }
  }
  const fallbackValue = options.fallbackText ?? shareData?.url ?? shareData?.text ?? shareData?.title ?? "";
  const copied = await copyText(fallbackValue, { nav, doc: options.doc });
  if (copied && options.feedbackButton) {
    showCopiedFeedback(options.feedbackButton);
  }
  return { shared: false, cancelled: false, copiedFallback: copied };
}

export function createInfoIconSvg() {
  const svgNs = ["http:", "", "www.w3.org", "2000", "svg"].join("/");
  const svg = document.createElementNS(svgNs, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "2.25");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  for (const [tag, attrs] of [
    ["circle", { cx: "12", cy: "12", r: "10" }],
    ["line", { x1: "12", y1: "16", x2: "12", y2: "12" }],
    ["line", { x1: "12", y1: "8", x2: "12.01", y2: "8" }],
  ]) {
    const el = document.createElementNS(svgNs, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    svg.append(el);
  }
  return svg;
}
