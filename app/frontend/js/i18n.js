const COOKIE_NAME = 'koinohrista_lang';

let currentLang = detectInitialLang();
let dictionary = { ui: {}, phrases: {}, patterns: [] };
let fallbackDictionary = { ui: {}, phrases: {}, patterns: [] };

function readCookie(name) {
  const match = document.cookie.match(new RegExp('(?:^|; )' + name + '=([^;]*)'));
  return match ? decodeURIComponent(match[1]) : null;
}

function writeCookie(name, value, days = 365) {
  const expires = new Date(Date.now() + days * 864e5).toUTCString();
  document.cookie = `${name}=${encodeURIComponent(value)}; expires=${expires}; path=/; SameSite=Lax`;
}

function detectInitialLang() {
  const saved = readCookie(COOKIE_NAME);
  if (saved === 'el' || saved === 'en') return saved;
  const browserLangs = navigator.languages?.length ? navigator.languages : [navigator.language || 'el'];
  const primary = String(browserLangs[0] || '').toLowerCase();
  return primary.startsWith('el') ? 'el' : 'en';
}

async function fetchLocaleFile(lang) {
  const res = await fetch(`/locales/${lang}.json?v=${Date.now()}`, { cache: 'no-store' });
  if (!res.ok) throw new Error(`Failed to load locale ${lang}`);
  return res.json();
}

export async function initI18n() {
  document.documentElement.lang = currentLang;
  try {
    if (!Object.keys(fallbackDictionary.ui).length) {
      fallbackDictionary = await fetchLocaleFile('el');
    }
    dictionary = currentLang === 'el' ? fallbackDictionary : await fetchLocaleFile(currentLang);
  } catch (err) {
    console.error('i18n load error:', err);
    dictionary = fallbackDictionary;
  }
}

export function getLang() {
  return currentLang;
}

export async function setLang(lang) {
  if (lang !== 'el' && lang !== 'en') return;
  currentLang = lang;
  writeCookie(COOKIE_NAME, lang);
  await initI18n();
  window.dispatchEvent(new CustomEvent('langChanged', { detail: { lang } }));
}

export function t(key) {
  return dictionary.ui?.[key] ?? fallbackDictionary.ui?.[key] ?? key;
}

function applyTranslationString(str) {
  if (!str) return str;
  const trimmed = str.trim();
  if (!trimmed) return str;

  const phrases = dictionary.phrases || {};
  if (phrases[trimmed]) {
    return str.replace(trimmed, phrases[trimmed]);
  }

  let result = trimmed;
  const patterns = dictionary.patterns || [];
  for (const [find, rep] of patterns) {
    if (result.includes(find)) {
      result = result.split(find).join(rep);
    }
  }
  return result !== trimmed ? str.replace(trimmed, result) : str;
}

export function tp(text) {
  return applyTranslationString(String(text ?? ''));
}

export function getMonthName(month) {
  const idx = Number(month) - 1;
  const list = dictionary.ui?.months || fallbackDictionary.ui?.months || [];
  return list[idx] || '';
}

const origTextMap = new WeakMap();

export function translateContainer(root = document.body) {
  if (!root) return;

  if (root.querySelectorAll) {
    root.querySelectorAll('[data-i18n-html]').forEach((el) => {
      const key = el.getAttribute('data-i18n-html');
      const htmlVal = dictionary.html?.[key] ?? fallbackDictionary.html?.[key];
      if (htmlVal) el.innerHTML = htmlVal;
    });
  }

  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
  let node;
  while ((node = walker.nextNode())) {
    const parentTag = node.parentElement?.tagName;
    if (parentTag === 'TEXTAREA' || parentTag === 'SCRIPT' || parentTag === 'STYLE') continue;
    if (node.parentElement?.closest('[data-i18n-html]')) continue;
    if (!origTextMap.has(node)) {
      origTextMap.set(node, node.nodeValue);
    }
    const orig = origTextMap.get(node);
    const translated = applyTranslationString(orig);
    if (node.nodeValue !== translated) {
      node.nodeValue = translated;
    }
  }

  if (root.querySelectorAll) {
    root.querySelectorAll('[placeholder], [title], [data-label]').forEach((el) => {
      ['placeholder', 'title', 'data-label'].forEach((attr) => {
        const origKey = `data-i18n-orig-${attr}`;
        if (!el.hasAttribute(origKey)) {
          el.setAttribute(origKey, el.getAttribute(attr) || '');
        }
        const origVal = el.getAttribute(origKey);
        const translated = applyTranslationString(origVal);
        if (el.getAttribute(attr) !== translated) {
          el.setAttribute(attr, translated);
        }
      });
    });
  }
}

let observerStarted = false;
export function observeTranslations(target = document.body) {
  if (!target || observerStarted) return;
  observerStarted = true;
  const observer = new MutationObserver((mutations) => {
    for (const m of mutations) {
      m.addedNodes.forEach((n) => {
        if (n.nodeType === Node.ELEMENT_NODE) translateContainer(n);
        else if (n.nodeType === Node.TEXT_NODE && n.parentElement) translateContainer(n.parentElement);
      });
    }
  });
  observer.observe(target, { childList: true, subtree: true });
}

const nativeAlert = window.alert.bind(window);
const nativeConfirm = window.confirm.bind(window);
window.alert = (msg) => nativeAlert(tp(msg));
window.confirm = (msg) => nativeConfirm(tp(msg));

window.i18n = { initI18n, getLang, setLang, t, tp, getMonthName, translateContainer, observeTranslations };
