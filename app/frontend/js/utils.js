/**
 * Koinohrista v2 — Pure Vanilla ES6+ Frontend Utilities.
 * Zero framework dependencies, zero build step.
 */

const HEX_COLOR_RE = /^#[0-9A-Fa-f]{6}$/;
const CURRENCY_TOKEN_RE = /^(?:€|\$|£|¥|CHF|EUR|USD|GBP|BGN|RON|ALL|RSD|PLN|SEK|лв\.?|ден\.?)/i;
const TRAILING_CURRENCY_TOKEN_RE = /(?:€|\$|£|¥|CHF|EUR|USD|GBP|BGN|RON|ALL|RSD|PLN|SEK|лв\.?|ден\.?)$/i;

const VALID_THEMES = new Set(["light", "dark", "high_contrast"]);
const VALID_ACCENTS = new Set(["warm", "calm", "custom"]);
const VALID_FONT_SCALES = new Set(["100", "120", "140"]);
const VALID_DIRECTIONS = new Set(["ltr", "rtl"]);

const LOCALE_MAP = {
  el: "el-GR",
  en: "en-US",
};

/**
 * Strip leading and trailing whitespace and known currency symbols/codes.
 * @param {string} input
 * @param {string[] | undefined} tokens
 * @returns {string}
 */
function stripCurrencyTokens(input, tokens) {
  let text = input.trim();
  let changed = true;
  while (changed && text.length > 0) {
    changed = false;
    for (const token of tokens ?? []) {
      if (text.toUpperCase().startsWith(token)) {
        text = text.slice(token.length).trim();
        changed = true;
      }
      if (text.toUpperCase().endsWith(token)) {
        text = text.slice(0, -token.length).trim();
        changed = true;
      }
    }
    if (tokens) continue;
    const leadingMatch = text.match(CURRENCY_TOKEN_RE);
    if (leadingMatch) {
      text = text.slice(leadingMatch[0].length).trim();
      changed = true;
    }
    const trailingMatch = text.match(TRAILING_CURRENCY_TOKEN_RE);
    if (trailingMatch) {
      text = text.slice(0, text.length - trailingMatch[0].length).trim();
      changed = true;
    }
  }
  return text;
}

/**
 * Normalize a raw user numeric input (supporting comma `,`, dot `.`,
 * thousands separators, whitespace, and currency symbols) into a canonical
 * decimal string (`"1234.56"`, `"-0.5"`) or `null` if invalid.
 *
 * @param {string | number | null | undefined} raw
 * @param {{ currencyTokens?: string[], groupSeparator?: string }} [options]
 * @returns {string | null}
 */
export function parseDecimalInput(raw, { currencyTokens, groupSeparator } = {}) {
  if (raw === null || raw === undefined || typeof raw === "boolean") {
    return null;
  }
  if (typeof raw === "number") {
    if (!Number.isFinite(raw)) {
      return null;
    }
    const text = Object.is(raw, -0) ? "0" : String(raw);
    return /^-?\d+(?:\.\d+)?$/.test(text) ? text : null;
  }
  if (typeof raw !== "string") {
    return null;
  }

  let text = raw
    .replace(/[\u00A0\u2009\u202F]/g, " ")
    .replace(/\u2212/g, "-")
    .trim();
  if (!text) {
    return null;
  }

  let sign = "";
  const extractSign = () => {
    if (text.startsWith("+") || text.startsWith("-")) {
      if (sign) {
        return false;
      }
      sign = text[0];
      text = text.slice(1).trim();
    }
    return true;
  };

  if (!extractSign()) {
    return null;
  }
  const tokens = currencyTokens?.filter(Boolean).map((token) => token.toUpperCase());
  text = stripCurrencyTokens(text, tokens);
  if (!extractSign()) {
    return null;
  }
  text = stripCurrencyTokens(text, tokens);

  if (!text || !/^[0-9., ]+$/.test(text)) {
    return null;
  }

  // Validate space thousands grouping before removing spaces.
  if (text.includes(" ")) {
    const firstSepIdx = Math.min(
      text.includes(".") ? text.indexOf(".") : text.length,
      text.includes(",") ? text.indexOf(",") : text.length,
    );
    const spaceInt = text.slice(0, firstSepIdx);
    const spaceRest = text.slice(firstSepIdx);
    if (spaceRest.includes(" ")) {
      return null;
    }
    if (!/^\d{1,3}(?: \d{3})+$/.test(spaceInt)) {
      return null;
    }
    text = text.replace(/ /g, "");
  }

  const hadCurrencyToken = tokens?.some((token) => raw.toUpperCase().includes(token));
  if (hadCurrencyToken && (groupSeparator === "." || groupSeparator === ",")) {
    const [whole, group] = text.split(groupSeparator);
    if (/^[1-9]\d{0,2}$/.test(whole) && /^\d{3}$/.test(group)
      && text === whole + groupSeparator + group) {
      text = whole + group;
    }
  }
  const dotCount = (text.match(/\./g) || []).length;
  const commaCount = (text.match(/,/g) || []).length;

  let intPart = "";
  let fracPart = "";

  if (dotCount > 0 && commaCount > 0) {
    const lastDot = text.lastIndexOf(".");
    const lastComma = text.lastIndexOf(",");
    const decimalSep = lastComma > lastDot ? "," : ".";
    const thousandsSep = decimalSep === "," ? "." : ",";
    const decimalIdx = Math.max(lastDot, lastComma);

    intPart = text.slice(0, decimalIdx);
    fracPart = text.slice(decimalIdx + 1);

    if (!fracPart || fracPart.includes(thousandsSep) || fracPart.includes(decimalSep)) {
      return null;
    }
    if (intPart.includes(decimalSep)) {
      return null;
    }
    const groupedRe = new RegExp(`^\\d{1,3}(?:\\${thousandsSep}\\d{3})+$`);
    if (!groupedRe.test(intPart)) {
      return null;
    }
    intPart = intPart.split(thousandsSep).join("");
  } else if (commaCount === 1) {
    [intPart, fracPart] = text.split(",");
    if (!fracPart) {
      return null;
    }
    if (!intPart) {
      intPart = "0";
    }
  } else if (commaCount > 1) {
    if (!/^\d{1,3}(?:,\d{3})+$/.test(text)) {
      return null;
    }
    intPart = text.replace(/,/g, "");
  } else if (dotCount === 1) {
    [intPart, fracPart] = text.split(".");
    if (!fracPart) {
      return null;
    }
    if (!intPart) {
      intPart = "0";
    }
  } else if (dotCount > 1) {
    if (!/^\d{1,3}(?:\.\d{3})+$/.test(text)) {
      return null;
    }
    intPart = text.replace(/\./g, "");
  } else {
    intPart = text;
  }

  if (!/^\d+$/.test(intPart) || (fracPart && !/^\d+$/.test(fracPart))) {
    return null;
  }

  const normalizedInt = intPart.replace(/^0+(?=\d)/, "") || "0";
  const normalized = fracPart ? `${normalizedInt}.${fracPart}` : normalizedInt;
  const isZero = /^0(?:\.0+)?$/.test(normalized);

  if (sign === "-" && !isZero) {
    return `-${normalized}`;
  }
  return normalized;
}

/**
 * Resolve a short app locale (`"el"`, `"en"`) to a BCP 47 locale tag.
 * @param {string} [locale]
 * @returns {string}
 */
function resolveLocale(locale = "el") {
  const cleaned = String(locale || "el").trim();
  return LOCALE_MAP[cleaned.toLowerCase()] || cleaned || "el-GR";
}

/**
 * Format a numeric value for localized decimal display (comma `,` in `el`, dot `.` in `en`).
 *
 * @param {string | number | null | undefined} value
 * @param {string} [locale="el"]
 * @param {{ minimumFractionDigits?: number, maximumFractionDigits?: number, decimals?: number, useGrouping?: boolean }} [options]
 * @returns {string}
 */
export function formatDecimalDisplay(value, locale = "el", options = {}) {
  const amount = parseDecimalInput(value);
  if (amount === null) {
    return "";
  }
  const hasFixed = typeof options.decimals === "number";
  const minFrac = hasFixed ? options.decimals : (options.minimumFractionDigits ?? 0);
  const maxFrac = hasFixed ? options.decimals : (options.maximumFractionDigits ?? 4);

  return new Intl.NumberFormat(resolveLocale(locale), {
    minimumFractionDigits: minFrac,
    maximumFractionDigits: Math.max(minFrac, maxFrac),
    useGrouping: options.useGrouping,
  }).format(amount);
}

export function currencyNumberFormat(currency = "EUR", locale = "el", options = {}) {
  const code = String(currency || "EUR").trim().toUpperCase() || "EUR";
  const tag = resolveLocale(locale);
  const min = options.decimals ?? options.minimumFractionDigits;
  const max = options.decimals ?? options.maximumFractionDigits;
  const digits = {
    minimumFractionDigits: min,
    maximumFractionDigits: min !== undefined && max !== undefined ? Math.max(min, max) : max,
  };
  if (/^[A-Z]{3}$/.test(code)) {
    return new Intl.NumberFormat(tag, { style: "currency", currency: code, ...digits });
  }
  return new Intl.NumberFormat(tag, {
    minimumFractionDigits: min ?? 2,
    maximumFractionDigits: Math.max(min ?? 2, max ?? 2),
  });
}

/**
 * Format a monetary value with currency symbol according to locale.
 *
 * @param {string | number | null | undefined} value
 * @param {string} [currency="EUR"]
 * @param {string} [locale="el"]
 * @param {{ decimals?: number, minimumFractionDigits?: number, maximumFractionDigits?: number }} [options]
 * @returns {string}
 */
export function formatCurrency(value, currency = "EUR", locale = "el", options = {}) {
  const amount = parseDecimalInput(value);
  if (amount === null) {
    return "";
  }
  const formatter = currencyNumberFormat(currency, locale, options);
  const formatted = formatter.format(amount);
  return formatter.resolvedOptions().style === "currency"
    ? formatted
    : `${formatted} ${String(currency).trim().toUpperCase()}`;
}

/**
 * Validate a strict 6-digit `#RRGGBB` HEX color string.
 * @param {string | null | undefined} hex
 * @returns {string | null}
 */
function normalizeHexColor(hex) {
  if (typeof hex !== "string") {
    return null;
  }
  const cleaned = hex.trim();
  if (!HEX_COLOR_RE.test(cleaned)) {
    return null;
  }
  return cleaned.toUpperCase();
}

/**
 * Parse a normalized `#RRGGBB` string into `[r, g, b]` integers (0..255).
 * @param {string} normalizedHex
 * @returns {[number, number, number]}
 */
function hexToRgb(normalizedHex) {
  return [
    parseInt(normalizedHex.slice(1, 3), 16),
    parseInt(normalizedHex.slice(3, 5), 16),
    parseInt(normalizedHex.slice(5, 7), 16),
  ];
}

/**
 * Blend two `#RRGGBB` colors and return an uppercase `#RRGGBB` string.
 * @param {string} baseHex
 * @param {string} targetHex
 * @param {number} ratio - Weight of `targetHex` in `[0, 1]`.
 * @returns {string}
 */
function mixHex(baseHex, targetHex, ratio) {
  const [r1, g1, b1] = hexToRgb(baseHex);
  const [r2, g2, b2] = hexToRgb(targetHex);
  const clamp = (n) => Math.max(0, Math.min(255, Math.round(n)));
  const r = clamp(r1 + (r2 - r1) * ratio);
  const g = clamp(g1 + (g2 - g1) * ratio);
  const b = clamp(b1 + (b2 - b1) * ratio);
  return `#${[r, g, b].map((c) => c.toString(16).padStart(2, "0")).join("").toUpperCase()}`;
}

/**
 * Compute accessible foreground text color (`"#000000"` or `"#FFFFFF"`) for a given
 * `#RRGGBB` background color using WCAG 2.1 relative luminance.
 *
 * @param {string} hex
 * @returns {"#000000" | "#FFFFFF"}
 */
export function computeContrastTextColor(hex) {
  const normalized = normalizeHexColor(hex);
  if (!normalized) {
    return "#FFFFFF";
  }
  const linearize = (channel) => {
    const srgb = channel / 255;
    return srgb <= 0.04045 ? srgb / 12.92 : ((srgb + 0.055) / 1.055) ** 2.4;
  };
  const [r, g, b] = hexToRgb(normalized);
  const luminance = 0.2126 * linearize(r) + 0.7152 * linearize(g) + 0.0722 * linearize(b);
  const contrastWhite = 1.05 / (luminance + 0.05);
  const contrastBlack = (luminance + 0.05) / 0.05;
  return contrastWhite >= contrastBlack ? "#FFFFFF" : "#000000";
}

/**
 * Apply 2-axis theme/accent, fluid font-scale, and text-direction attributes
 * onto the root element (`document.documentElement`) in sync with `tokens.css`.
 *
 * @param {{
 *   themeMode?: string,
 *   theme_mode?: string,
 *   accentPreset?: string,
 *   accent_preset?: string,
 *   accentCustomHex?: string | null,
 *   accent_custom_hex?: string | null,
 *   fontScalePct?: number | string,
 *   font_scale_pct?: number | string,
 *   dir?: string,
 *   text_direction?: string,
 *   lang?: string,
 *   ui_language?: string,
 * }} [prefs]
 * @param {HTMLElement | null} [root]
 */
export function applyAccessibilityPreferences(prefs = {}, root = globalThis.document?.documentElement ?? null) {
  const rawTheme = String(prefs.themeMode ?? prefs.theme_mode ?? "light");
  const themeMode = VALID_THEMES.has(rawTheme) ? rawTheme : "light";

  const rawAccent = String(prefs.accentPreset ?? prefs.accent_preset ?? "warm");
  const accentPreset = VALID_ACCENTS.has(rawAccent) ? rawAccent : "warm";

  const rawScale = String(prefs.fontScalePct ?? prefs.font_scale_pct ?? "100");
  const fontScalePct = VALID_FONT_SCALES.has(rawScale) ? rawScale : "100";

  const rawDir = String(prefs.dir ?? prefs.text_direction ?? "ltr").toLowerCase();
  const dir = VALID_DIRECTIONS.has(rawDir) ? rawDir : "ltr";

  const rawLang = prefs.lang ?? prefs.ui_language ?? null;
  const accentCustomHex = normalizeHexColor(prefs.accentCustomHex ?? prefs.accent_custom_hex);
  const customActive = themeMode !== "high_contrast" && accentPreset === "custom" && accentCustomHex !== null;

  if (root && typeof root.setAttribute === "function") {
    root.setAttribute("data-theme", themeMode);
    root.setAttribute("data-accent", accentPreset);
    root.setAttribute("data-font-scale", fontScalePct);
    root.setAttribute("dir", dir);
    if (typeof rawLang === "string" && rawLang.trim()) {
      const shortLang = rawLang.trim().toLowerCase();
      root.setAttribute("lang", shortLang === "el" ? "el-GR" : shortLang);
    }

    if (root.style && typeof root.style.setProperty === "function") {
      if (customActive) {
        const textColor = computeContrastTextColor(accentCustomHex);
        const hoverColor = mixHex(accentCustomHex, "#000000", 0.18);
        const subtleColor = mixHex(accentCustomHex, "#FFFFFF", 0.86);
        root.style.setProperty("--accent-custom-hex", accentCustomHex);
        root.style.setProperty("--accent-custom-hover", hoverColor);
        root.style.setProperty("--accent-custom-subtle", subtleColor);
        root.style.setProperty("--accent-custom-text", textColor);
      } else if (typeof root.style.removeProperty === "function") {
        root.style.removeProperty("--accent-custom-hex");
        root.style.removeProperty("--accent-custom-hover");
        root.style.removeProperty("--accent-custom-subtle");
        root.style.removeProperty("--accent-custom-text");
      }
    }
  }

  return {
    themeMode,
    accentPreset,
    accentCustomHex: customActive ? accentCustomHex : null,
    accentCustomText: customActive ? computeContrastTextColor(accentCustomHex) : null,
    fontScalePct: Number(fontScalePct),
    dir,
    lang: typeof rawLang === "string" && rawLang.trim() ? rawLang.trim().toLowerCase() : null,
  };
}
