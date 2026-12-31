/**
 * Koinohrista v2 — Pure Vanilla ES6+ HTTP API Client.
 * Uses `fetch` with `credentials: "same-origin"`, generates `Idempotency-Key`
 * headers, maps HTTP errors to friendly i18n messages, and provides button
 * idempotency locks to prevent accidental double-submissions.
 */

import { t } from "./i18n.js";

/** @type {WeakSet<HTMLElement>} */
const lockedButtons = new WeakSet();
let fallbackKeyCounter = 0;
/** @type {((error: ApiError) => void) | null} */
let unauthorizedHandler = null;

/**
 * Friendly API Error wrapping HTTP status, i18n user message, and diagnostic detail.
 */
export class ApiError extends Error {
  /** @param {Record<string, any>} [opts] */
  constructor(opts = {}) {
    const status = Number.isFinite(opts.status) ? Number(opts.status) : 0;
    const userMessage = opts.userMessage ?? mapHttpErrorToMessage(status, opts.payload, { path: opts.path });
    super(userMessage);
    this.name = "ApiError";
    this.status = status;
    this.userMessage = userMessage;
    this.detail = opts.detail ?? null;
    this.payload = opts.payload ?? null;
    this.path = opts.path ?? "";
    this.isNetworkError = Boolean(opts.isNetworkError || status === 0 && !opts.isAborted);
    this.isAuthError = status === 401;
    this.isForbidden = status === 403;
    this.isNotFound = status === 404;
    this.isConflict = status === 409;
    this.isValidationError = status === 400 || status === 422;
    this.isSubscriptionRequired = status === 402;
    this.isAborted = Boolean(opts.isAborted);
  }
}

/**
 * Generate a unique `Idempotency-Key` using `crypto.randomUUID()` with a
 * `crypto.getRandomValues()` RFC 4122 v4 fallback for non-HTTPS LAN access.
 *
 * @returns {string}
 */
export function generateIdempotencyKey() {
  const cryptoObj = globalThis.crypto;
  if (cryptoObj && typeof cryptoObj.randomUUID === "function") {
    return cryptoObj.randomUUID();
  }
  if (cryptoObj && typeof cryptoObj.getRandomValues === "function") {
    const bytes = new Uint8Array(16);
    cryptoObj.getRandomValues(bytes);
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  }
  fallbackKeyCounter += 1;
  const stamp = Date.now().toString(36);
  const rand = Math.random().toString(36).slice(2, 10);
  return `kh-${stamp}-${fallbackKeyCounter}-${rand}`;
}

/**
 * Convert an HTTP status code & optional backend payload into a friendly i18n message.
 * Never exposes raw technical error codes or stack traces to end users.
 *
 * @param {number} status
 * @param {unknown} [payload]
 * @param {{ path?: string }} [context]
 * @returns {string}
 */
export function mapHttpErrorToMessage(status, payload = null, context = {}) {
  const errorKey = payload?.detail?.error_key;
  if (typeof errorKey === "string" && errorKey.startsWith("finance_v2.advance_")) return t(errorKey);
  const path = String(context?.path || "");
  const detailText =
    payload && typeof payload === "object" && "detail" in payload && typeof payload.detail === "string"
      ? payload.detail.toLowerCase()
      : "";

  if (status === 0) {
    return t("errors.network_error");
  }
  if (status === 401) {
    if (path.includes("/auth/login")) {
      return t("auth.invalid_credentials");
    }
    if (detailText.includes("magic")) {
      return t("auth.magic_link_expired");
    }
    return t("auth.session_expired");
  }
  if (status === 402) {
    return t("errors.subscription_required");
  }
  if (status === 403) {
    return t("errors.forbidden");
  }
  if (status === 404) {
    return t("errors.not_found");
  }
  if (status === 409) {
    return t("errors.conflict_error");
  }
  if (status === 400 || status === 422) {
    return t("errors.validation_error");
  }
  if (status === 429) {
    return t("errors.rate_limited");
  }
  if (status >= 500) {
    return t("errors.server_error");
  }
  return t("errors.unknown_error");
}

/**
 * Register a global callback invoked whenever an API call returns HTTP 401.
 * @param {((error: ApiError) => void) | null} handler
 */
export function setUnauthorizedHandler(handler) {
  unauthorizedHandler = typeof handler === "function" ? handler : null;
}

function notifyUnauthorized(error) {
  if (typeof unauthorizedHandler === "function") {
    try {
      unauthorizedHandler(error);
    } catch {
      // Do not break error propagation.
    }
  }
  const win = globalThis.window;
  if (win && typeof win.dispatchEvent === "function" && typeof globalThis.CustomEvent === "function") {
    win.dispatchEvent(
      new globalThis.CustomEvent("authRequired", {
        detail: {
          status: error.status,
          path: error.path,
          message: error.userMessage,
        },
      }),
    );
  }
}

/**
 * Lock an interactive button while an async action executes (Idempotency UI guard).
 * Ignores re-entrant clicks until the returned promise settles.
 *
 * @template T
 * @param {HTMLElement | null | undefined} button
 * @param {() => Promise<T>} taskFn
 * @returns {Promise<T | undefined>}
 */
export async function withButtonLock(button, taskFn) {
  if (typeof taskFn !== "function") {
    return undefined;
  }
  if (!button) {
    return taskFn();
  }
  const el = /** @type {HTMLButtonElement} */ (button);
  if (lockedButtons.has(el) || el.disabled || el.getAttribute?.("aria-busy") === "true") {
    return undefined;
  }

  const prevDisabled = "disabled" in el ? Boolean(el.disabled) : false;
  const prevBusy = el.getAttribute?.("aria-busy");
  lockedButtons.add(el);
  if ("disabled" in el) {
    el.disabled = true;
  }
  el.setAttribute?.("aria-busy", "true");

  try {
    return await taskFn();
  } finally {
    lockedButtons.delete(el);
    if ("disabled" in el) {
      el.disabled = prevDisabled;
    }
    if (prevBusy === null || prevBusy === undefined) {
      el.removeAttribute?.("aria-busy");
    } else {
      el.setAttribute?.("aria-busy", prevBusy);
    }
  }
}

/**
 * Serialize a plain object into a URL query string, skipping null/undefined/empty values.
 * @param {Record<string, unknown> | null | undefined} params
 * @returns {string}
 */
export function buildQueryString(params) {
  if (!params || typeof params !== "object") {
    return "";
  }
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === null || value === undefined || value === "") {
      continue;
    }
    search.set(key, String(value));
  }
  const encoded = search.toString();
  return encoded ? `?${encoded}` : "";
}

function isBodyInitLike(value) {
  return (
    typeof value === "string" ||
    (typeof FormData !== "undefined" && value instanceof FormData) ||
    (typeof URLSearchParams !== "undefined" && value instanceof URLSearchParams) ||
    (typeof Blob !== "undefined" && value instanceof Blob) ||
    (typeof ArrayBuffer !== "undefined" && value instanceof ArrayBuffer)
  );
}

async function parseResponsePayload(response) {
  if (response.status === 204 || response.status === 205) {
    return null;
  }
  const text = typeof response.text === "function" ? await response.text() : "";
  if (!text) {
    return null;
  }
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

/**
 * Perform a same-origin `fetch` request with JSON serialization, optional
 * `Idempotency-Key`, `keepalive` support, and friendly `ApiError` normalization.
 * @param {string} path
 * @param {Record<string, any>} [options]
 * @returns {Promise<any>}
 */
export async function apiRequest(path, options = {}) {
  const explicitFetch = options.fetchImpl;
  if (!explicitFetch && typeof globalThis.fetch !== "function") {
    throw new ApiError({ status: 0, path, isNetworkError: true });
  }

  const method = String(options.method || "GET").toUpperCase();
  const url = `${path}${buildQueryString(options.params)}`;
  /** @type {Record<string, string>} */
  const headers = {
    Accept: "application/json",
    ...(options.headers || {}),
  };

  if (options.idempotencyKey === true) {
    headers["Idempotency-Key"] = generateIdempotencyKey();
  } else if (typeof options.idempotencyKey === "string" && options.idempotencyKey.trim()) {
    headers["Idempotency-Key"] = options.idempotencyKey.trim();
  }

  /** @type {RequestInit} */
  const fetchInit = {
    method,
    credentials: "same-origin",
    headers,
  };

  if (options.keepalive) {
    fetchInit.keepalive = true;
  }
  if (options.signal) {
    fetchInit.signal = options.signal;
  }
  if (options.body !== undefined) {
    if (isBodyInitLike(options.body)) {
      fetchInit.body = /** @type {BodyInit} */ (options.body);
    } else {
      if (!headers["Content-Type"]) {
        headers["Content-Type"] = "application/json";
      }
      fetchInit.body = JSON.stringify(options.body);
    }
  }

  let response;
  try {
    response = explicitFetch
      ? await explicitFetch(url, fetchInit)
      : await globalThis.fetch(url, fetchInit);
  } catch (err) {
    if (err && typeof err === "object" && "name" in err && err.name === "AbortError") {
      throw new ApiError({ status: 0, userMessage: "", path, isAborted: true });
    }
    throw new ApiError({
      status: 0,
      path,
      detail: err instanceof Error ? err.message : String(err),
      isNetworkError: true,
    });
  }

  const payload = await parseResponsePayload(response);
  if (!response.ok) {
    const detail = payload && typeof payload === "object" && "detail" in payload ? payload.detail : payload;
    const apiErr = new ApiError({
      status: response.status,
      userMessage: mapHttpErrorToMessage(response.status, payload, { path }),
      detail,
      payload,
      path,
    });
    if (response.status === 401 && !options.skipAuthEvent) {
      notifyUnauthorized(apiErr);
    }
    if (response.status === 402 && !options.skipSubscriptionEvent && globalThis.window?.dispatchEvent && typeof globalThis.CustomEvent === "function") {
      globalThis.window.dispatchEvent(
        new globalThis.CustomEvent("subscriptionRequired", {
          detail: { status: 402, path, message: apiErr.userMessage },
        }),
      );
    }
    throw apiErr;
  }

  return /** @type {T} */ (payload);
}

export function apiGet(path, params = null, options = {}) {
  return apiRequest(path, { ...options, method: "GET", params });
}

export function apiPost(path, body = undefined, options = {}) {
  return apiRequest(path, { ...options, method: "POST", body });
}

export function apiPatch(path, body = undefined, options = {}) {
  return apiRequest(path, { ...options, method: "PATCH", body });
}

export function apiDelete(path, options = {}) {
  return apiRequest(path, { ...options, method: "DELETE" });
}
