/**
 * Koinohrista v2 — Global Locale-Aware Numeric Input Sanitizer & Currency Badge Decorator.
 */
import { getLanguage } from "./core/i18n.js";
import { store } from "./core/store.js";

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

  doc.addEventListener("input", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLInputElement)) return;
    const mode = target.getAttribute("inputmode");
    if (mode === "numeric") {
      const cleaned = target.value.replace(/[^0-9]/g, "");
      if (target.value !== cleaned) target.value = cleaned;
    } else if (mode === "decimal") {
      const sep = getLocaleDecimalSeparator();
      const otherSep = sep === "," ? "." : ",";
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

  const decorateCurrencyInputs = () => {
    const currency = store.getState().context?.base_currency || "EUR";
    const symbol = currency === "EUR" ? "€" : currency === "USD" ? "$" : currency === "GBP" ? "£" : currency;
    for (const input of doc.querySelectorAll('input[inputmode="decimal"]')) {
      if (!(input instanceof HTMLInputElement) || input.dataset.currencyDecorated === "1") continue;
      const hint = (input.id + " " + (input.name || "") + " " + (input.getAttribute("aria-label") || "")).toLowerCase();
      const isMoney = /(amount|price|cost|total|fee|balance|payment|rent|charge|euro|eur|sum)/.test(hint)
        && !/(pct|percent|share|mills|day|ttl|count|qty|quantity|liter|litre)/.test(hint);
      if (!isMoney) continue;
      input.dataset.currencyDecorated = "1";
      const wrap = doc.createElement("div");
      wrap.className = "currency-input-wrap";
      const badge = doc.createElement("span");
      badge.className = "currency-input-suffix";
      badge.textContent = symbol;
      badge.setAttribute("aria-hidden", "true");
      input.parentNode?.insertBefore(wrap, input);
      wrap.appendChild(input);
      wrap.appendChild(badge);
    }
  };

  const observer = new MutationObserver(() => decorateCurrencyInputs());
  observer.observe(doc.body, { childList: true, subtree: true });
  decorateCurrencyInputs();
}