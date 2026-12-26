/**
 * Koinohrista v2 — Global Locale-Aware Numeric Input Sanitizer & Currency Badge Decorator.
 */
import { getLanguage, onLanguageChange } from "./core/i18n.js";
import { store } from "./core/store.js";
import { enhanceTableActions } from "./core/_table_actions.js";
import { enhanceSortableDateColumns } from "./core/_table_sort.js";
import { currencyNumberFormat, parseDecimalInput } from "./utils.js";

function isMoneyInput(input) {
  if (input.inputMode !== "decimal") return false;
  if (input.dataset.currency) return true;
  const hint = `${input.id} ${input.name} ${input.getAttribute("aria-label") || ""}`.toLowerCase();
  return /(amount|price|cost|total|fee|balance|payment|rent|charge|euro|eur|sum)/.test(hint)
    && !/(pct|percent|share|mills|day|ttl|count|qty|quantity|liter|litre)/.test(hint);
}

function moneyInputFormat(input) {
  const currency = input.dataset.currency || store.getState().baseCurrency;
  const precision = input.dataset.currencyDecimals;
  const decimals = /^[0-4]$/.test(precision) ? Number(precision) : undefined;
  const formatter = currencyNumberFormat(currency, getLanguage(), { decimals });
  const { currency: code, maximumFractionDigits: scale } = formatter.resolvedOptions();
  const parts = formatter.formatToParts(1234.5);
  return {
    code: code || currency,
    scale,
    symbol: parts.find((part) => part.type === "currency")?.value || currency,
    group: parts.find((part) => part.type === "group")?.value,
  };
}

function toMinorUnits(value, scale, bound = 0) {
  if (value === null) return null;
  const negative = value.startsWith("-");
  const [whole, fraction = ""] = value.replace(/^-/, "").split(".");
  const magnitude = BigInt(whole + fraction.slice(0, scale).padEnd(scale, "0"));
  const units = negative ? -magnitude : magnitude;
  if (!/[1-9]/.test(fraction.slice(scale))) return units;
  if (bound === 0) return null;
  return bound === (negative ? -1 : 1) ? units + BigInt(bound) : units;
}

function allowsNegative(input) {
  return input.dataset.allowNegative === "true" || Number(input.getAttribute("min")) < 0;
}

function isPowerOfTenBigInt(n) {
  if (n <= 0n) return false;
  let x = n;
  while (x > 1n) {
    if (x % 10n !== 0n) return false;
    x /= 10n;
  }
  return true;
}

function isPowerOfTenNumber(n) {
  if (!Number.isFinite(n) || n <= 0) return false;
  const exp = Math.round(Math.log10(n));
  return Math.abs(n - 10 ** exp) < 1e-12 * Math.max(1, n);
}

function getCursorStepPower(input, sep, minPower = -Infinity) {
  const text = input.value;
  const caret = input.selectionEnd ?? text.length;
  let sepIdx = text.indexOf(sep);
  if (sepIdx === -1 && minPower < 0) {
    const otherSep = sep === "," ? "." : ",";
    sepIdx = text.indexOf(otherSep);
  }
  const intEnd = sepIdx === -1 ? text.length : sepIdx;
  const totalIntDigits = (text.slice(0, intEnd).match(/\d/g) || []).length;
  if (caret <= intEnd) {
    if (totalIntDigits === 0) return 0;
    const intDigitsLeft = (text.slice(0, caret).match(/\d/g) || []).length;
    return totalIntDigits - Math.max(1, intDigitsLeft);
  }
  const fracDigitsLeft = (text.slice(intEnd + 1, caret).match(/\d/g) || []).length;
  return Math.max(minPower, -fracDigitsLeft);
}

function restoreCursorForPower(input, power, sep) {
  if (globalThis.document?.activeElement !== input || typeof input.setSelectionRange !== "function") return;
  const text = input.value;
  const sepIdx = text.indexOf(sep);
  const intEnd = sepIdx === -1 ? text.length : sepIdx;
  let pos = intEnd;
  if (power >= 0) {
    const totalIntDigits = (text.slice(0, intEnd).match(/\d/g) || []).length;
    const targetDigits = Math.max(0, totalIntDigits - power);
    if (targetDigits === 0) {
      pos = text.startsWith("-") ? 1 : 0;
    } else {
      let seen = 0;
      for (let i = 0; i < intEnd; i += 1) {
        if (/\d/.test(text[i])) {
          seen += 1;
          if (seen === targetDigits) {
            pos = i + 1;
            break;
          }
        }
      }
    }
  } else if (sepIdx !== -1) {
    const targetFrac = -power;
    let seen = 0;
    pos = text.length;
    for (let i = sepIdx + 1; i < text.length; i += 1) {
      if (/\d/.test(text[i])) {
        seen += 1;
        if (seen === targetFrac) {
          pos = i + 1;
          break;
        }
      }
    }
  }
  input.setSelectionRange(pos, pos);
}

function stepMoneyInput(input, direction, shiftKey, scale) {
  const draft = input.value.trim().replace(/[.,]$/, "");
  const current = toMinorUnits(parseDecimalInput(draft), scale);
  if (current === null && draft && draft !== "-") return;
  const sep = getLocaleDecimalSeparator();
  const configured = toMinorUnits(parseDecimalInput(input.getAttribute("step")), scale);
  const useCustomStep = configured !== null && configured > 0n && !isPowerOfTenBigInt(configured);
  const power = useCustomStep ? null : getCursorStepPower(input, sep, -scale);
  const step = useCustomStep ? configured : 10n ** BigInt(scale + power);
  const min = toMinorUnits(parseDecimalInput(input.getAttribute("min")), scale, 1)
    ?? (allowsNegative(input) || current < 0n ? null : 0n);
  const max = toMinorUnits(parseDecimalInput(input.getAttribute("max")), scale, -1);
  if (min !== null && max !== null && min > max) return;

  let next = (current ?? 0n) + BigInt(direction * (shiftKey ? 10 : 1)) * step;
  if (min !== null && next < min) next = min;
  if (max !== null && next > max) next = max;
  const digits = (next < 0n ? -next : next).toString().padStart(scale + 1, "0");
  const localized = scale ? digits.slice(0, -scale) + sep + digits.slice(-scale) : digits;
  input.value = (next < 0n ? "-" : "") + localized;
  if (power !== null) restoreCursorForPower(input, power, sep);
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

function getLocaleDecimalSeparator() {
  const ctx = store.getState().context;
  const lang = getLanguage() || ctx?.accessibility?.ui_language || "el";
  const country = ctx?.locale_country_code || (lang === "en" ? "US" : "GR");
  const locale = `${lang}-${country}`;
  try {
    const parts = new Intl.NumberFormat(locale).formatToParts(1.1);
    const dec = parts.find((p) => p.type === "decimal")?.value;
    if (dec === "," || dec === ".") return dec;
  } catch {
    // Fallback below
  }
  return lang === "en" ? "." : ",";
}

export function bindGlobalNumericAndCurrencyEnhancements() {
  const doc = globalThis.document;
  if (!doc) return;

  const moneyDrafts = new WeakMap();
  doc.addEventListener("beforeinput", ({ target }) => {
    if (target instanceof HTMLInputElement && isMoneyInput(target)) moneyDrafts.set(target, target.value);
  }, true);

  const isMoneyDraft = (input, value, scale, separator) => {
    const acceptNegative = allowsNegative(input) || moneyDrafts.get(input)?.startsWith("-");
    const unsigned = value.startsWith("-") && acceptNegative ? value.slice(1) : value;
    const [whole, fraction, extra] = unsigned.split(separator);
    return /^\d*$/.test(whole) && extra === undefined
      && (fraction === undefined || (scale > 0 && /^\d*$/.test(fraction) && fraction.length <= scale));
  };

  doc.addEventListener("paste", (event) => {
    const input = event.target;
    if (!(input instanceof HTMLInputElement) || !isMoneyInput(input)
      || input.disabled || input.readOnly || input.selectionStart === null || !event.clipboardData) return;
    event.preventDefault();
    const { code, scale, symbol, group } = moneyInputFormat(input);
    const separator = getLocaleDecimalSeparator();
    const amount = parseDecimalInput(event.clipboardData.getData("text/plain"), {
      currencyTokens: [code, symbol],
      groupSeparator: group !== separator ? group : undefined,
    });
    if (amount === null) return;
    const pasted = amount.replace(".", separator);
    const start = input.selectionStart;
    const end = input.selectionEnd;
    const draft = input.value.slice(0, start) + pasted + input.value.slice(end);
    if (!isMoneyDraft(input, draft, scale, separator)) return;
    input.setRangeText(pasted, start, end, "end");
    input.dispatchEvent(new Event("input", { bubbles: true }));
  }, true);

  doc.addEventListener("input", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLInputElement)) return;
    if (event.isComposing) return;
    const mode = target.getAttribute("inputmode");
    if (mode === "numeric") {
      const cleaned = target.value.replace(/[^0-9]/g, "");
      if (target.value !== cleaned) target.value = cleaned;
    } else if (mode === "decimal") {
      const sep = getLocaleDecimalSeparator();
      const otherSep = sep === "," ? "." : ",";
      if (isMoneyInput(target)) {
        const draft = target.value.replaceAll(otherSep, sep).replaceAll("\u2212", "-");
        const { scale } = moneyInputFormat(target);
        const value = isMoneyDraft(target, draft, scale, sep) ? draft : moneyDrafts.get(target) ?? "";
        if (target.value !== value) {
          const caret = target.selectionStart;
          target.value = value;
          if (caret !== null) target.setSelectionRange(Math.min(caret, value.length), Math.min(caret, value.length));
        }
        moneyDrafts.set(target, value);
        return;
      }
      let cleaned = target.value.replaceAll(otherSep, sep).replace(/[^0-9.,]/g, "");
      const firstIdx = cleaned.indexOf(sep);
      if (firstIdx !== -1) {
        const head = cleaned.slice(0, firstIdx + 1);
        const tail = cleaned.slice(firstIdx + 1).replaceAll(sep, "");
        cleaned = head + tail;
      }
      if (target.value !== cleaned) {
        const pos = target.selectionStart;
        target.value = cleaned;
        if (typeof pos === "number") {
          const nextPos = Math.min(pos, cleaned.length);
          target.setSelectionRange(nextPos, nextPos);
        }
      }
    }
  }, true);

  const stepNumericInput = (target, dir, shiftKey = false) => {
    if (!(target instanceof HTMLInputElement) || target.disabled || target.readOnly) return;
    const mode = target.getAttribute("inputmode");
    if (mode !== "decimal" && mode !== "numeric") return;
    if (isMoneyInput(target)) {
      stepMoneyInput(target, dir, shiftKey, moneyInputFormat(target).scale);
      return;
    }

    const sep = getLocaleDecimalSeparator();
    const stepAttr = Number(target.getAttribute("step"));
    const hasCustomStep = Number.isFinite(stepAttr) && stepAttr > 0 && !isPowerOfTenNumber(stepAttr);
    const power = hasCustomStep ? null : getCursorStepPower(target, sep, mode === "numeric" ? 0 : -Infinity);
    const baseStep = hasCustomStep ? stepAttr : 10 ** power;
    const step = shiftKey ? baseStep * 10 : baseStep;

    const raw = target.value.trim();
    const parsedStr = raw ? parseDecimalInput(raw) : "0";
    const currentNum = parsedStr !== null && Number.isFinite(Number(parsedStr)) ? Number(parsedStr) : 0;

    const minAttr = target.getAttribute("min");
    const maxAttr = target.getAttribute("max");
    const allowNeg =
      target.dataset.allowNegative === "true" ||
      (minAttr !== null && minAttr !== "" && Number(minAttr) < 0) ||
      raw.startsWith("-");
    const minVal = minAttr !== null && minAttr !== "" && Number.isFinite(Number(minAttr))
      ? Number(minAttr)
      : allowNeg
        ? -Infinity
        : 0;
    const maxVal = maxAttr !== null && maxAttr !== "" && Number.isFinite(Number(maxAttr))
      ? Number(maxAttr)
      : Infinity;

    let nextNum = Math.max(minVal, Math.min(maxVal, currentNum + dir * step));
    if (mode === "numeric") {
      nextNum = Math.round(nextNum);
      target.value = String(nextNum);
    } else {
      const fracLen = parsedStr && parsedStr.includes(".") ? parsedStr.split(".")[1].length : 0;
      const stepDecimals = baseStep < 1 ? (power !== null ? Math.max(0, -power) : String(baseStep).split(".")[1]?.length || 0) : 0;
      const decimals = Math.max(fracLen, stepDecimals);
      const formatted = decimals > 0 ? nextNum.toFixed(decimals).replace(".", sep) : String(Math.round(nextNum * 1e6) / 1e6).replace(".", sep);
      target.value = formatted;
    }
    if (power !== null) restoreCursorForPower(target, power, sep);
    target.dispatchEvent(new Event("input", { bubbles: true }));
  };

  doc.addEventListener("keydown", (event) => {
    if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
    const target = event.target;
    if (!(target instanceof HTMLInputElement) || target.disabled || target.readOnly) return;
    const mode = target.getAttribute("inputmode");
    if (mode !== "decimal" && mode !== "numeric") return;
    event.preventDefault();
    stepNumericInput(target, event.key === "ArrowUp" ? 1 : -1, event.shiftKey);
  }, true);

  doc.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.defaultPrevented || event.isComposing) return;
    const target = event.target;
    if (!(target instanceof HTMLInputElement)) return;
    const form = target.form;
    if (!form) return;
    const submitBtn = /** @type {HTMLButtonElement | null} */ (
      form.querySelector('button[type="submit"]:not(:disabled), input[type="submit"]:not(:disabled)')
    );
    if (!submitBtn) return;
    event.preventDefault();
    if (typeof form.requestSubmit === "function") {
      form.requestSubmit(submitBtn);
    } else {
      submitBtn.click();
    }
  });

  const getDateOrder = () => {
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
  };

  const isoToLocalizedDate = (isoVal) => {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(isoVal || "").trim());
    if (!m) return "";
    const [, year, month, day] = m;
    const map = { year, month, day };
    const { order, sep } = getDateOrder();
    return order.map((k) => map[k]).join(sep);
  };

  const localizedDateToIso = (rawVal) => {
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
  };

  const decorateLocaleDateInput = (dateInput) => {
    if (!(dateInput instanceof HTMLInputElement)) return;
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
        // Αν ο χρήστης πάτησε διαχωριστικό μετά από 1 ψηφίο (π.χ. "5/" -> "05/" ή "05/8/" -> "05/08/")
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
  };

  const decorateNumericAndCurrencyInputs = () => {
    for (const dateInput of doc.querySelectorAll('input[type="date"]')) {
      decorateLocaleDateInput(dateInput);
    }

    for (const input of doc.querySelectorAll('input[inputmode="decimal"], input[inputmode="numeric"]')) {
      if (!(input instanceof HTMLInputElement) || input.dataset.numericDecorated === "1") continue;
      input.dataset.numericDecorated = "1";

      const isMoney = isMoneyInput(input);

      const wrap = doc.createElement("div");
      wrap.className = isMoney ? "numeric-input-wrap has-currency" : "numeric-input-wrap";
      input.parentNode?.insertBefore(wrap, input);
      wrap.appendChild(input);

      if (isMoney) {
        moneyDrafts.set(input, input.value);
        const badge = doc.createElement("span");
        badge.className = "currency-input-suffix";
        badge.textContent = moneyInputFormat(input).symbol;
        badge.setAttribute("aria-hidden", "true");
        wrap.appendChild(badge);
      }

      const stepBtns = doc.createElement("span");
      stepBtns.className = "numeric-step-btns";
      stepBtns.setAttribute("aria-hidden", "true");

      const makeStepBtn = (dir, glyph) => {
        const btn = doc.createElement("button");
        btn.type = "button";
        btn.tabIndex = -1;
        btn.className = "numeric-step-btn";
        btn.textContent = glyph;
        btn.addEventListener("pointerdown", (ev) => {
          ev.preventDefault();
          input.focus();
          stepNumericInput(input, dir, ev.shiftKey);
        });
        return btn;
      };

      stepBtns.appendChild(makeStepBtn(1, "▲"));
      stepBtns.appendChild(makeStepBtn(-1, "▼"));
      wrap.appendChild(stepBtns);
    }
  };

  const observer = new MutationObserver(() => {
    decorateNumericAndCurrencyInputs();
    enhanceTableActions(doc);
    enhanceSortableDateColumns(doc);
  });
  observer.observe(doc.body, { childList: true, subtree: true });
  decorateNumericAndCurrencyInputs();
  enhanceTableActions(doc);
  enhanceSortableDateColumns(doc);

  const refreshCurrencyBadges = () => {
    for (const wrapper of doc.querySelectorAll(".numeric-input-wrap.has-currency")) {
      wrapper.querySelector(".currency-input-suffix").textContent = moneyInputFormat(wrapper.querySelector("input")).symbol;
    }
  };
  store.on("contextUpdated", refreshCurrencyBadges);
  onLanguageChange(refreshCurrencyBadges);
}
