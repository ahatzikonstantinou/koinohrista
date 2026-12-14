/**
 * Koinohrista v2 — Pure Vanilla ES6+ Internationalization (i18n) Core.
 * Loads `/static/locales/{lang}.json`, resolves `t(key, params)`, and safely
 * hydrates DOM nodes via `data-i18n`, `data-i18n-aria`, `data-i18n-placeholder`,
 * and `data-i18n-title` using `textContent` / attributes (XSS-safe).
 */

export const SUPPORTED_LANGUAGES = Object.freeze(["el", "en"]);
const DEFAULT_LANGUAGE = "el";
const LOCALE_TAG_MAP = Object.freeze({
  el: "el-GR",
  en: "en-US",
});

/** @type {Map<string, Record<string, unknown>>} */
const dictionaryCache = new Map();
/** @type {Map<string, Promise<Record<string, unknown>>>} */
const inFlightLoads = new Map();
/** @type {Set<(lang: string, dict: Record<string, unknown>) => void>} */
const languageListeners = new Set();

let currentLanguage = detectInitialLanguage();

function detectInitialLanguage() {
  const docLang = globalThis.document?.documentElement?.getAttribute?.("lang");
  return normalizeLanguage(docLang || DEFAULT_LANGUAGE);
}

/**
 * Normalize a language tag (e.g. `"el-GR"` -> `"el"`) to a supported dictionary code.
 * @param {string | null | undefined} lang
 * @returns {"el" | "en"}
 */
export function normalizeLanguage(lang) {
  if (typeof lang !== "string") {
    return DEFAULT_LANGUAGE;
  }
  const base = lang.trim().toLowerCase().split("-")[0].split("_")[0];
  return SUPPORTED_LANGUAGES.includes(base) ? /** @type {"el" | "en"} */ (base) : DEFAULT_LANGUAGE;
}

/**
 * Resolve a short app language code to a BCP 47 tag.
 * @param {string} [lang]
 * @returns {string}
 */
export function toBcp47Locale(lang = currentLanguage) {
  const normalized = normalizeLanguage(lang);
  return LOCALE_TAG_MAP[normalized] || "el-GR";
}

/**
 * Return the currently active UI language (`"el"` or `"en"`).
 * @returns {"el" | "en"}
 */
export function getLanguage() {
  return currentLanguage;
}

/**
 * Register a preloaded locale dictionary directly into cache.
 * @param {string} lang
 * @param {Record<string, unknown>} dictionary
 */
export function registerLocaleDictionary(lang, dictionary) {
  if (!dictionary || typeof dictionary !== "object") {
    return;
  }
  const normalized = normalizeLanguage(lang);
  dictionaryCache.set(normalized, dictionary);
}

/**
 * Return the cached dictionary for `lang` (or an empty object if not yet loaded).
 * @param {string} [lang]
 * @returns {Record<string, unknown>}
 */
export function getLocaleDictionary(lang = currentLanguage) {
  return dictionaryCache.get(normalizeLanguage(lang)) || {};
}

/**
 * Load `/static/locales/{lang}.json` with in-memory caching and deduplication.
 * @param {string} [lang]
 * @param {{ fetchImpl?: typeof fetch, basePath?: string }} [options]
 * @returns {Promise<Record<string, unknown>>}
 */
export async function loadLocale(lang = currentLanguage, options = {}) {
  const normalized = normalizeLanguage(lang);
  if (dictionaryCache.has(normalized)) {
    return /** @type {Record<string, unknown>} */ (dictionaryCache.get(normalized));
  }
  if (inFlightLoads.has(normalized)) {
    return /** @type {Promise<Record<string, unknown>>} */ (inFlightLoads.get(normalized));
  }

  const explicitFetch = options.fetchImpl;
  if (!explicitFetch && typeof globalThis.fetch !== "function") {
    return {};
  }

  const basePath = (options.basePath || "/static/locales").replace(/\/+$/, "");
  const loadPromise = (async () => {
    try {
      const url = `${basePath}/${normalized}.json`;
      const init = {
        credentials: "same-origin",
        headers: { Accept: "application/json" },
      };
      const response = explicitFetch ? await explicitFetch(url, init) : await globalThis.fetch(url, init);
      if (!response.ok) {
        throw new Error(`Failed to load locale ${normalized}: HTTP ${response.status}`);
      }
      const data = await response.json();
      if (data && typeof data === "object") {
        dictionaryCache.set(normalized, data);
        return data;
      }
      return {};
    } finally {
      inFlightLoads.delete(normalized);
    }
  })();

  inFlightLoads.set(normalized, loadPromise);
  return loadPromise;
}

/**
 * Switch the active language, load its dictionary, update `<html lang/dir>`,
 * optionally hydrate the DOM, and notify language subscribers.
 *
 * @param {string} lang
 * @param {{ fetchImpl?: typeof fetch, hydrate?: boolean, root?: ParentNode | null }} [options]
 * @returns {Promise<Record<string, unknown>>}
 */
export async function setLanguage(lang, options = {}) {
  const normalized = normalizeLanguage(lang);
  const dict = await loadLocale(normalized, { fetchImpl: options.fetchImpl });
  currentLanguage = normalized;

  const docEl = globalThis.document?.documentElement;
  if (docEl && typeof docEl.setAttribute === "function") {
    docEl.setAttribute("lang", normalized);
    const metaDir = dict?.meta && typeof dict.meta === "object" ? /** @type {{ dir?: string }} */ (dict.meta).dir : null;
    if (metaDir === "ltr" || metaDir === "rtl") {
      docEl.setAttribute("dir", metaDir);
    }
  }

  if (options.hydrate !== false) {
    hydrateDom(options.root ?? globalThis.document ?? null);
  }

  for (const listener of languageListeners) {
    try {
      listener(normalized, dict);
    } catch {
      // Keep UI resilient if an individual listener fails.
    }
  }
  return dict;
}

/**
 * Subscribe to active language changes. Returns an unsubscribe callback.
 * @param {(lang: string, dict: Record<string, unknown>) => void} listener
 * @returns {() => void}
 */
export function onLanguageChange(listener) {
  if (typeof listener !== "function") {
    return () => {};
  }
  languageListeners.add(listener);
  return () => {
    languageListeners.delete(listener);
  };
}

function lookupKey(dict, key) {
  if (!dict || typeof dict !== "object" || typeof key !== "string" || !key) {
    return undefined;
  }
  const parts = key.split(".");
  let cursor = /** @type {unknown} */ (dict);
  for (const part of parts) {
    if (!cursor || typeof cursor !== "object" || !Object.prototype.hasOwnProperty.call(cursor, part)) {
      return undefined;
    }
    cursor = /** @type {Record<string, unknown>} */ (cursor)[part];
  }
  return typeof cursor === "string" ? cursor : undefined;
}

function interpolateParams(template, params) {
  if (!params || typeof params !== "object") {
    return template;
  }
  return template.replace(/\{([a-zA-Z0-9_]+)\}/g, (match, name) => {
    if (!Object.prototype.hasOwnProperty.call(params, name)) {
      return match;
    }
    const val = params[name];
    return val === null || val === undefined ? "" : String(val);
  });
}

/**
 * Translate a dot-separated i18n key (`t("errors.network_error")`) with `{param}`
 * interpolation and fallback to cached default locale or key itself.
 *
 * @param {string} key
 * @param {Record<string, unknown>} [params]
 * @param {string | null} [fallback]
 * @returns {string}
 */
export function t(key, params = {}, fallback = null) {
  if (typeof key !== "string" || !key) {
    return fallback ?? "";
  }
  const activeDict = dictionaryCache.get(currentLanguage);
  let resolved = lookupKey(activeDict, key);
  if (resolved === undefined && currentLanguage !== DEFAULT_LANGUAGE) {
    resolved = lookupKey(dictionaryCache.get(DEFAULT_LANGUAGE), key);
  }
  if (resolved === undefined) {
    resolved = typeof fallback === "string" ? fallback : key;
  }
  return interpolateParams(resolved, params);
}

/**
 * Check whether a translation key resolves in the active or default cached dictionary.
 * @param {string} key
 * @returns {boolean}
 */
export function hasKey(key) {
  if (lookupKey(dictionaryCache.get(currentLanguage), key) !== undefined) {
    return true;
  }
  return currentLanguage !== DEFAULT_LANGUAGE
    && lookupKey(dictionaryCache.get(DEFAULT_LANGUAGE), key) !== undefined;
}

function parseNodeParams(el) {
  const raw = el.getAttribute?.("data-i18n-params");
  if (!raw) {
    return {};
  }
  try {
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

/**
 * Hydrate all `[data-i18n]`, `[data-i18n-aria]`, `[data-i18n-placeholder]`, and
 * `[data-i18n-title]` elements inside `root` safely using `textContent` / attributes.
 *
 * @param {ParentNode | null} [root]
 */
export function hydrateDom(root = globalThis.document ?? null) {
  if (!root || typeof root.querySelectorAll !== "function") {
    return;
  }

  for (const el of root.querySelectorAll("[data-i18n]")) {
    const key = el.getAttribute("data-i18n");
    if (key) {
      el.textContent = t(key, parseNodeParams(el));
    }
  }

  for (const el of root.querySelectorAll("[data-i18n-aria]")) {
    const key = el.getAttribute("data-i18n-aria");
    if (key) {
      el.setAttribute("aria-label", t(key, parseNodeParams(el)));
    }
  }

  for (const el of root.querySelectorAll("[data-i18n-placeholder]")) {
    const key = el.getAttribute("data-i18n-placeholder");
    if (key) {
      el.setAttribute("placeholder", t(key, parseNodeParams(el)));
    }
  }

  for (const el of root.querySelectorAll("[data-i18n-title]")) {
    const key = el.getAttribute("data-i18n-title");
    if (key) {
      el.setAttribute("title", t(key, parseNodeParams(el)));
    }
  }
}

/**
 * Format a 1..12 month number as a localized standalone month name (`Intl.DateTimeFormat`).
 * @param {number} month
 * @param {string} [lang]
 * @returns {string}
 */
export function formatLocalizedMonth(month, lang = currentLanguage) {
  const monthNum = Number(month);
  if (!Number.isInteger(monthNum) || monthNum < 1 || monthNum > 12) {
    return "";
  }
  const date = new Date(Date.UTC(2026, monthNum - 1, 1));
  return new Intl.DateTimeFormat(toBcp47Locale(lang), {
    month: "long",
    timeZone: "UTC",
  }).format(date);
}

/**
 * Format an ISO date string (`YYYY-MM-DD`) or `Date` using the active locale.
 * @param {string | Date | null | undefined} value
 * @param {string} [lang]
 * @returns {string}
 */
export function formatLocalizedDate(value, lang = currentLanguage) {
  if (!value) {
    return "";
  }
  const parsed = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(parsed.getTime())) {
    return String(value);
  }
  return new Intl.DateTimeFormat(toBcp47Locale(lang), {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(parsed);
}
