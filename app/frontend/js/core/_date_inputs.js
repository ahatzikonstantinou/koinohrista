/**
 * Koinohrista v2 — Locale-Aware Date Input Overlay (`input[type="date"]`).
 * Extracted from `_shell_enhancements.js` to keep active shell modules < 450 lines.
 */
import { getLanguage } from "./i18n.js";
import { store } from "./store.js";

function getDateOrder() {
  const ctx = store.getState().context;
  const lang = (getLanguage() || ctx?.accessibility?.ui_language || "el").toLowerCase();
  const country = (ctx?.locale_country_code || (lang === "en" ? "US" : "GR")).toUpperCase();
  const locale = lang === "el" ? "el-GR" : `${lang}-${country}`;
  try {
    const parts = new Intl.DateTimeFormat(locale).formatToParts(new Date(2026, 11, 25));
    const order = parts.filter((p) => p.type === "day" || p.type === "month" || p.type === "year").map((p) => p.type);
    const sep = parts.find((p) => p.type === "literal")?.value || "/";
    if (order.length === 3) return { order, sep };
  } catch {
    // Fallback below
  }
  return lang === "en" && country === "US"
    ? { order: ["month", "day", "year"], sep: "/" }
    : { order: ["day", "month", "year"], sep: "/" };
}

function isoToLocalizedDate(isoVal) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(isoVal || "").trim());
  if (!m) return "";
  const [, year, month, day] = m;
  const map = { year, month, day };
  const { order, sep } = getDateOrder();
  return order.map((k) => map[k]).join(sep);
}

function localizedDateToIso(rawVal) {
  const cleaned = String(rawVal || "").trim();
  if (!cleaned) return "";
  if (/^\d{4}-\d{2}-\d{2}$/.test(cleaned)) return cleaned;
  const nums = cleaned.split(/[^0-9]+/).filter(Boolean);
  if (nums.length !== 3) return null;
  const { order } = getDateOrder();
  const map = {};
  order.forEach((k, idx) => { map[k] = nums[idx]; });
  const y = Number(map.year);
  const mo = Number(map.month);
  const d = Number(map.day);
  if (!Number.isInteger(y) || y < 1900 || y > 2100 || mo < 1 || mo > 12 || d < 1 || d > 31) return null;
  const dt = new Date(Date.UTC(y, mo - 1, d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== mo - 1 || dt.getUTCDate() !== d) return null;
  return `${String(y).padStart(4, "0")}-${String(mo).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
}

export function decorateLocaleDateInput(dateInput, doc = globalThis.document) {
  if (!doc || !(dateInput instanceof HTMLInputElement)) return;
  const { order, sep } = getDateOrder();
  const lang = (getLanguage() || "el").toLowerCase();
  const phMap = lang === "el" ? { day: "ΗΗ", month: "ΜΜ", year: "ΕΕΕΕ" } : { day: "DD", month: "MM", year: "YYYY" };
  const placeholder = order.map((k) => phMap[k]).join(sep);

  if (dateInput.dataset.localeDateDecorated === "1") {
    const existingDisplay = /** @type {HTMLInputElement | null} */ (dateInput.parentElement?.querySelector(".locale-date-display"));
    if (existingDisplay) {
      existingDisplay.placeholder = placeholder;
      existingDisplay.disabled = dateInput.disabled;
      const synced = isoToLocalizedDate(dateInput.value);
      if (doc.activeElement !== existingDisplay && existingDisplay.value !== synced) {
        existingDisplay.value = synced;
      }
    }
    return;
  }

  dateInput.dataset.localeDateDecorated = "1";
  const wrap = doc.createElement("div");
  wrap.className = "locale-date-wrap";

  const displayInput = doc.createElement("input");
  displayInput.type = "text";
  displayInput.className = "locale-date-display";
  displayInput.placeholder = placeholder;
  displayInput.autocomplete = "off";
  displayInput.disabled = dateInput.disabled;
  displayInput.required = dateInput.required;
  displayInput.value = isoToLocalizedDate(dateInput.value);
  if (dateInput.getAttribute("aria-label")) {
    displayInput.setAttribute("aria-label", dateInput.getAttribute("aria-label") || "");
  }

  const pickerBtn = doc.createElement("button");
  pickerBtn.type = "button";
  pickerBtn.tabIndex = -1;
  pickerBtn.className = "locale-date-picker-btn";
  pickerBtn.textContent = "📅";
  pickerBtn.disabled = dateInput.disabled;

  dateInput.tabIndex = -1;
  dateInput.setAttribute("aria-hidden", "true");
  dateInput.classList.add("locale-date-native");

  dateInput.parentNode?.insertBefore(wrap, dateInput);
  wrap.appendChild(displayInput);
  wrap.appendChild(dateInput);
  wrap.appendChild(pickerBtn);

  const syncFromNative = () => {
    displayInput.value = isoToLocalizedDate(dateInput.value);
  };
  dateInput.addEventListener("change", syncFromNative);
  dateInput.addEventListener("input", syncFromNative);

  const valDesc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value");
  if (valDesc?.set && valDesc?.get) {
    Object.defineProperty(dateInput, "value", {
      configurable: true,
      get() {
        return valDesc.get.call(this);
      },
      set(v) {
        valDesc.set.call(this, v);
        displayInput.value = isoToLocalizedDate(v);
      },
    });
  }

  displayInput.addEventListener("input", (ev) => {
    const isDeleting = Boolean(ev && "inputType" in ev && String(ev.inputType || "").startsWith("delete"));
    let raw = displayInput.value.replace(/[^0-9/.-]/g, "");

    if (!isDeleting) {
      raw = raw
        .replace(/^(\d)[/.-]$/, (_, d1) => `0${d1}${sep}`)
        .replace(new RegExp(`^(\\d{2})\\${sep}(\\d)[/.-]$`), (_, p1, d2) => `${p1}${sep}0${d2}${sep}`);

      const digitsOnly = raw.replace(/[^0-9]/g, "");
      if (!raw.includes(sep) && digitsOnly.length >= 2) {
        const p1 = digitsOnly.slice(0, 2);
        const rest = digitsOnly.slice(2);
        if (rest.length === 0) {
          raw = `${p1}${sep}`;
        } else if (rest.length < 2) {
          raw = `${p1}${sep}${rest}`;
        } else {
          raw = `${p1}${sep}${rest.slice(0, 2)}${sep}${rest.slice(2, 6)}`;
        }
      } else if (raw.split(sep).length === 2) {
        const [p1, p2Raw] = raw.split(sep);
        const p2Digits = p2Raw.replace(/[^0-9]/g, "");
        if (p1.length === 2 && p2Digits.length >= 2) {
          raw = `${p1}${sep}${p2Digits.slice(0, 2)}${sep}${p2Digits.slice(2, 6)}`;
        }
      }
    }

    if (displayInput.value !== raw) {
      displayInput.value = raw;
    }

    const iso = localizedDateToIso(displayInput.value);
    if (iso !== null) {
      valDesc?.set?.call(dateInput, iso);
      dateInput.dispatchEvent(new Event("input", { bubbles: true }));
      dateInput.dispatchEvent(new Event("change", { bubbles: true }));
    }
  });

  displayInput.addEventListener("blur", () => {
    const iso = localizedDateToIso(displayInput.value);
    if (iso === "") {
      valDesc?.set?.call(dateInput, "");
    } else if (iso !== null) {
      valDesc?.set?.call(dateInput, iso);
      displayInput.value = isoToLocalizedDate(iso);
    } else {
      displayInput.value = isoToLocalizedDate(dateInput.value);
    }
  });

  pickerBtn.addEventListener("click", () => {
    if (dateInput.disabled) return;
    if (typeof dateInput.showPicker === "function") {
      try {
        dateInput.showPicker();
        return;
      } catch {
        // Fallback below
      }
    }
    dateInput.focus();
    dateInput.click();
  });
}

export function enhanceLocaleDateInputs(doc = globalThis.document) {
  if (!doc) return;
  for (const dateInput of doc.querySelectorAll('input[type="date"]')) {
    decorateLocaleDateInput(dateInput, doc);
  }
}
