/**
 * Koinohrista v2 — Main Workspace Shell Controls & UI Bindings.
 * Cohesive internal module imported by `./main_shell.js` (unidirectional DAG).
 */

import {
  ApiError,
  patchUiPreferences,
  withButtonLock,
} from "./core/api.js";
import {
  formatLocalizedMonth,
  getLanguage,
  setLanguage,
  t,
} from "./core/i18n.js";
import { store } from "./core/store.js";
import {
  createEl,
  openDialog,
  setChildren,
  showToast,
} from "./core/ui_primitives.js";

export const BUILDING_STORAGE_KEY = "koinohrista.v2.building_uuid";
export const PENDING_QUICK_PAYMENT_KEY = "koinohrista.v2.pending_quick_payment";
const HEX_COLOR_RE = /^#[0-9A-Fa-f]{6}$/;

export function getShellDomRefs(doc = globalThis.document) {
  return {
    buildingSelect: /** @type {HTMLSelectElement | null} */ (doc.getElementById("building-select")),
    monthSelect: /** @type {HTMLSelectElement | null} */ (doc.getElementById("period-month-select")),
    yearSelect: /** @type {HTMLSelectElement | null} */ (doc.getElementById("period-year-select")),
    switcherWrap: doc.getElementById("workspace-switcher-wrap"),
    switcherSelect: /** @type {HTMLSelectElement | null} */ (doc.getElementById("workspace-role-select")),
    guideBtn: /** @type {HTMLButtonElement | null} */ (doc.getElementById("guide-toggle-btn")),
    logoutBtn: /** @type {HTMLButtonElement | null} */ (doc.getElementById("logout-btn")),
    sidebarNav: doc.getElementById("sidebar-nav"),
    mobileNav: doc.getElementById("mobile-nav"),
    fabQuickAction: /** @type {HTMLButtonElement | null} */ (doc.getElementById("fab-quick-action")),
    viewRoot: doc.getElementById("view-root"),
    shellDialogHost: doc.getElementById("shell-dialog-host"),
    loginDialog: /** @type {HTMLDialogElement | null} */ (doc.getElementById("login-dialog")),
    loginForm: /** @type {HTMLFormElement | null} */ (doc.getElementById("login-form")),
    loginEmail: /** @type {HTMLInputElement | null} */ (doc.getElementById("login-email")),
    loginPassword: /** @type {HTMLInputElement | null} */ (doc.getElementById("login-password")),
    loginErrorAlert: doc.getElementById("login-error-alert"),
    loginSubmitBtn: /** @type {HTMLButtonElement | null} */ (doc.getElementById("login-submit-btn")),
    prefTheme: /** @type {HTMLSelectElement | null} */ (doc.getElementById("pref-theme-mode")),
    prefAccent: /** @type {HTMLSelectElement | null} */ (doc.getElementById("pref-accent-preset")),
    prefCustomHexWrap: doc.getElementById("pref-custom-hex-field"),
    prefCustomColor: /** @type {HTMLInputElement | null} */ (doc.getElementById("pref-accent-custom-color")),
    prefCustomHex: /** @type {HTMLInputElement | null} */ (doc.getElementById("pref-accent-custom-hex")),
    prefHcNote: doc.getElementById("pref-hc-lock-note"),
    prefFontScale: /** @type {HTMLSelectElement | null} */ (doc.getElementById("pref-font-scale")),
    prefLanguage: /** @type {HTMLSelectElement | null} */ (doc.getElementById("pref-ui-language")),
  };
}

export function getStorageItem(key) {
  try {
    return globalThis.localStorage?.getItem(key) || null;
  } catch {
    return null;
  }
}

export function setStorageItem(key, value) {
  try {
    if (!globalThis.localStorage) {
      return;
    }
    if (value) {
      globalThis.localStorage.setItem(key, value);
    } else {
      globalThis.localStorage.removeItem(key);
    }
  } catch {
    // Ignore storage quota or private browsing errors.
  }
}

export function resolveInitialBuildingUuid() {
  const params = new URLSearchParams(globalThis.location?.search || "");
  const fromQuery = params.get("building_uuid")?.trim() || null;
  return fromQuery || getStorageItem(BUILDING_STORAGE_KEY);
}

export function syncBuildingQueryParam(buildingUuid) {
  if (!globalThis.history?.replaceState || !globalThis.location) {
    return;
  }
  const url = new URL(globalThis.location.href);
  if (buildingUuid) {
    url.searchParams.set("building_uuid", buildingUuid);
  } else {
    url.searchParams.delete("building_uuid");
  }
  globalThis.history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
}

export function viewIdToHash(viewId) {
  return `#${String(viewId || "dashboard").replace(/_/g, "-")}`;
}

export function routeToViewId(rawHash) {
  const cleaned = String(rawHash || "").replace(/^#/, "").trim().toLowerCase();
  return cleaned ? cleaned.replace(/-/g, "_") : "dashboard";
}

export function populatePeriodControls(refs) {
  const { year, month } = store.getPeriod();
  const lang = getLanguage();

  if (refs.monthSelect) {
    const monthOpts = Array.from({ length: 12 }, (_, idx) => {
      const m = idx + 1;
      return createEl("option", { value: String(m), text: formatLocalizedMonth(m, lang) });
    });
    setChildren(refs.monthSelect, monthOpts);
    refs.monthSelect.value = String(month);
  }

  if (refs.yearSelect) {
    const baseYear = new Date().getFullYear();
    const minYear = Math.min(baseYear - 3, year - 1);
    const maxYear = Math.max(baseYear + 2, year + 1);
    const yearOpts = [];
    for (let y = maxYear; y >= minYear; y -= 1) {
      yearOpts.push(createEl("option", { value: String(y), text: String(y) }));
    }
    setChildren(refs.yearSelect, yearOpts);
    refs.yearSelect.value = String(year);
  }
}

export function renderBuildingSelector(refs, ctx) {
  if (!refs.buildingSelect) {
    return;
  }
  if (ctx?.building_uuid) {
    const opt = createEl("option", {
      value: ctx.building_uuid,
      text: ctx.building_name || ctx.building_uuid,
    });
    setChildren(refs.buildingSelect, [opt]);
    refs.buildingSelect.value = ctx.building_uuid;
    refs.buildingSelect.disabled = false;
  } else {
    setChildren(refs.buildingSelect, [
      createEl("option", { value: "", text: t("topbar.select_building") }),
    ]);
    refs.buildingSelect.value = "";
    refs.buildingSelect.disabled = true;
  }
}

export function renderWorkspaceSwitcher(refs, ctx) {
  if (!refs.switcherWrap || !refs.switcherSelect) {
    return;
  }
  const switcher = ctx?.workspace_switcher;
  if (!switcher?.show || !Array.isArray(switcher.options) || switcher.options.length < 2) {
    refs.switcherWrap.hidden = true;
    setChildren(refs.switcherSelect, []);
    return;
  }

  const opts = switcher.options.map((opt) =>
    createEl("option", { value: opt.role, text: t(opt.label_key, {}, opt.role) }),
  );
  setChildren(refs.switcherSelect, opts);
  refs.switcherSelect.value = switcher.active_role || ctx.active_role || "";
  refs.switcherWrap.hidden = false;
}

export function renderNavigation(refs, ctx, activeViewId, onReloadView) {
  const items = Array.isArray(ctx?.navigation_items) ? ctx.navigation_items : [];
  const sidebarButtons = [];
  const mobileButtons = [];

  for (const item of items) {
    const isActive = item.id === activeViewId;
    const guideId = item.guide_id || `nav-${item.id.replace(/_/g, "-")}`;
    const label = t(item.label_key, {}, item.id);

    const onSelect = () => {
      if (item.route && item.route.startsWith("/")) {
        globalThis.location.assign(item.route);
        return;
      }
      const nextHash = item.route?.startsWith("#") ? item.route : viewIdToHash(item.id);
      if (globalThis.location.hash !== nextHash) {
        globalThis.location.hash = nextHash;
      } else {
        onReloadView(item.id);
      }
    };

    sidebarButtons.push(
      createEl(
        "button",
        {
          type: "button",
          className: "nav-item",
          "data-nav-id": item.id,
          "data-guide-id": guideId,
          "aria-current": isActive ? "page" : null,
          onClick: onSelect,
        },
        [createEl("span", { text: label })],
      ),
    );

    if (item.mobile_primary) {
      mobileButtons.push(
        createEl(
          "button",
          {
            type: "button",
            className: "mobile-nav-item",
            "data-nav-id": item.id,
            "aria-current": isActive ? "page" : null,
            onClick: onSelect,
          },
          [createEl("span", { text: label })],
        ),
      );
    }
  }

  setChildren(refs.sidebarNav, sidebarButtons);
  setChildren(refs.mobileNav, mobileButtons);

  if (refs.fabQuickAction) {
    const canWrite = items.some((it) => !it.is_read_only && (it.id === "units" || it.id === "payments"));
    refs.fabQuickAction.hidden = !canWrite;
  }
}

export function updateNavActiveState(refs, activeViewId) {
  for (const container of [refs.sidebarNav, refs.mobileNav]) {
    if (!container) {
      continue;
    }
    for (const btn of container.querySelectorAll("[data-nav-id]")) {
      if (btn.getAttribute("data-nav-id") === activeViewId) {
        btn.setAttribute("aria-current", "page");
      } else {
        btn.removeAttribute("aria-current");
      }
    }
  }
}

export function syncAccessibilityControls(refs, prefs) {
  if (!prefs) {
    return;
  }
  const isHighContrast = prefs.theme_mode === "high_contrast";
  if (refs.prefTheme) {
    refs.prefTheme.value = prefs.theme_mode || "light";
  }
  if (refs.prefAccent) {
    refs.prefAccent.value = prefs.accent_preset || "warm";
    refs.prefAccent.disabled = isHighContrast;
  }
  if (refs.prefHcNote) {
    refs.prefHcNote.hidden = !isHighContrast;
  }
  const showCustom = !isHighContrast && prefs.accent_preset === "custom";
  if (refs.prefCustomHexWrap) {
    refs.prefCustomHexWrap.hidden = !showCustom;
  }
  const hexValue = prefs.accent_custom_hex || "#C2410C";
  if (refs.prefCustomColor) {
    refs.prefCustomColor.value = HEX_COLOR_RE.test(hexValue) ? hexValue : "#C2410C";
  }
  if (refs.prefCustomHex) {
    refs.prefCustomHex.value = hexValue;
  }
  if (refs.prefFontScale) {
    refs.prefFontScale.value = String(prefs.font_scale_pct || 100);
  }
  if (refs.prefLanguage) {
    refs.prefLanguage.value = prefs.ui_language || getLanguage();
  }
}

export function showLoginPrompt(refs, message = "") {
  if (!refs.loginDialog) {
    return;
  }
  if (refs.loginErrorAlert) {
    refs.loginErrorAlert.textContent = message;
    refs.loginErrorAlert.hidden = !message;
  }
  openDialog(refs.loginDialog, { closeOnBackdrop: false });
  refs.loginEmail?.focus();
}

export async function handlePreferenceUpdate(refs, patch, onLanguageSwitched) {
  const nextPrefs = store.setAccessibility(patch, { persistCache: true, syncLocale: true });
  syncAccessibilityControls(refs, nextPrefs);

  if (patch.ui_language) {
    await setLanguage(patch.ui_language, { hydrate: true });
    populatePeriodControls(refs);
    onLanguageSwitched?.();
  }

  const state = store.getState();
  if (!state.authenticated || state.isMagicLink) {
    return;
  }
  try {
    const updatedCtx = await patchUiPreferences({
      ...patch,
      building_uuid: state.buildingUuid,
      screen: state.activeView,
    });
    store.applyUiContext(updatedCtx);
    syncAccessibilityControls(refs, updatedCtx.accessibility);
  } catch (err) {
    if (!(err instanceof ApiError && err.isAuthError)) {
      showToast(err instanceof ApiError ? err.userMessage : t("errors.server_error"), {
        variant: "danger",
      });
    }
  }
}

export function bindAccessibilityEvents(refs, onLanguageSwitched) {
  refs.prefTheme?.addEventListener("change", () => {
    handlePreferenceUpdate(refs, { theme_mode: refs.prefTheme?.value }, onLanguageSwitched);
  });
  refs.prefAccent?.addEventListener("change", () => {
    const preset = refs.prefAccent?.value || "warm";
    const patch = { accent_preset: preset };
    if (preset === "custom") {
      const candidate = refs.prefCustomHex?.value.trim().toUpperCase();
      patch.accent_custom_hex = HEX_COLOR_RE.test(candidate || "") ? candidate : "#C2410C";
    }
    handlePreferenceUpdate(refs, patch, onLanguageSwitched);
  });
  refs.prefCustomColor?.addEventListener("input", () => {
    const hex = refs.prefCustomColor?.value.trim().toUpperCase();
    if (HEX_COLOR_RE.test(hex || "")) {
      if (refs.prefCustomHex) {
        refs.prefCustomHex.value = hex;
      }
      handlePreferenceUpdate(refs, { accent_preset: "custom", accent_custom_hex: hex }, onLanguageSwitched);
    }
  });
  refs.prefCustomHex?.addEventListener("change", () => {
    const hex = refs.prefCustomHex?.value.trim().toUpperCase();
    if (HEX_COLOR_RE.test(hex || "")) {
      handlePreferenceUpdate(refs, { accent_preset: "custom", accent_custom_hex: hex }, onLanguageSwitched);
    }
  });
  refs.prefFontScale?.addEventListener("change", () => {
    handlePreferenceUpdate(refs, { font_scale_pct: Number(refs.prefFontScale?.value || 100) }, onLanguageSwitched);
  });
  refs.prefLanguage?.addEventListener("change", () => {
    handlePreferenceUpdate(refs, { ui_language: refs.prefLanguage?.value || "el" }, onLanguageSwitched);
  });
}

export function submitLoginWithLock(refs, submitFn) {
  return withButtonLock(refs.loginSubmitBtn, submitFn);
}
