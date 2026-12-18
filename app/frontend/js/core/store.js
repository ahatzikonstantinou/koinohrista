/**
 * Koinohrista v2 — Reactive Global State Store & Custom Event Bus.
 * Manages Global Period (`year`/`month` -> `periodChanged`), Building selection,
 * Active Role (`roleChanged`), ViewModel context, and `localStorage`-cached
 * accessibility preferences (`applyAccessibilityPreferences`) to prevent FOUC.
 */
import { applyAccessibilityPreferences } from "../utils.js";
import { normalizeLanguage, setLanguage } from "./i18n.js";
export const PREFS_STORAGE_KEY = "koinohrista.v2.accessibility_prefs";
const VALID_DENSITIES = new Set(["bento_cards", "compact_grid"]);

function getSafeLocalStorage(explicitStorage = undefined) {
  if (explicitStorage !== undefined) {
    return explicitStorage;
  }
  try {
    return globalThis.localStorage ?? null;
  } catch {
    return null;
  }
}
function normalizePrefsPayload(prefs = {}) {
  if (!prefs || typeof prefs !== "object") {
    return null;
  }
  const themeMode = prefs.theme_mode ?? prefs.themeMode ?? "light";
  const accentPreset = prefs.accent_preset ?? prefs.accentPreset ?? "warm";
  const accentCustomHex = prefs.accent_custom_hex ?? prefs.accentCustomHex ?? null;
  const rawScale = Number(prefs.font_scale_pct ?? prefs.fontScalePct ?? 100);
  const fontScalePct = rawScale === 120 || rawScale === 140 ? rawScale : 100;
  const uiLanguage = normalizeLanguage(prefs.ui_language ?? prefs.uiLanguage ?? prefs.lang ?? "el");
  const rawDir = String(prefs.text_direction ?? prefs.dir ?? "ltr").toLowerCase();
  const textDirection = rawDir === "rtl" ? "rtl" : "ltr";

  return {
    theme_mode: themeMode,
    accent_preset: accentPreset,
    accent_custom_hex: accentCustomHex,
    font_scale_pct: fontScalePct,
    ui_language: uiLanguage,
    text_direction: textDirection,
  };
}
/**
 * Load cached accessibility preferences from `localStorage` without throwing.
 * @param {Storage | null} [storage]
 */
export function loadCachedAccessibilityPreferences(storage = undefined) {
  const storeRef = getSafeLocalStorage(storage);
  if (!storeRef || typeof storeRef.getItem !== "function") {
    return null;
  }
  try {
    const raw = storeRef.getItem(PREFS_STORAGE_KEY);
    if (!raw) {
      return null;
    }
    const parsed = JSON.parse(raw);
    return normalizePrefsPayload(parsed);
  } catch {
    return null;
  }
}
/**
 * Persist sanitized accessibility preferences to `localStorage` for FOUC prevention.
 * @param {Record<string, unknown>} prefs
 * @param {Storage | null} [storage]
 */
export function saveCachedAccessibilityPreferences(prefs, storage = undefined) {
  const normalized = normalizePrefsPayload(prefs);
  if (!normalized) {
    return null;
  }
  const storeRef = getSafeLocalStorage(storage);
  if (storeRef && typeof storeRef.setItem === "function") {
    try {
      storeRef.setItem(PREFS_STORAGE_KEY, JSON.stringify(normalized));
    } catch {
      // Ignore quota / private-browsing storage errors.
    }
  }
  return normalized;
}
/**
 * Apply cached accessibility attributes immediately onto `<html>` before data fetch
 * completes so the user sees zero theme/font-scale FOUC.
 *
 * @param {{ root?: HTMLElement | null, storage?: Storage | null }} [options]
 */
export function hydrateCachedAccessibilityPreferences(options = {}) {
  const cached = loadCachedAccessibilityPreferences(options.storage);
  if (!cached) {
    return null;
  }
  applyAccessibilityPreferences(cached, options.root);
  return cached;
}
function createInitialState(overrides = {}) {
  const now = new Date();
  const cachedPrefs = loadCachedAccessibilityPreferences(overrides.storage);
  const defaultPrefs = cachedPrefs || {
    theme_mode: "light",
    accent_preset: "warm",
    accent_custom_hex: null,
    font_scale_pct: 100,
    ui_language: "el",
    text_direction: "ltr",
  };

  return {
    year: Number.isInteger(overrides.year) ? overrides.year : now.getFullYear(),
    month:
      Number.isInteger(overrides.month) && overrides.month >= 1 && overrides.month <= 12
        ? overrides.month
        : now.getMonth() + 1,
    buildingUuid: overrides.buildingUuid ?? null,
    buildingName: overrides.buildingName ?? null,
    activeRole: overrides.activeRole ?? null,
    isMagicLink: Boolean(overrides.isMagicLink),
    shellType: overrides.shellType ?? null,
    shellUrl: overrides.shellUrl ?? null,
    organizationUuid: overrides.organizationUuid ?? null,
    userUuid: overrides.userUuid ?? null,
    activeView: overrides.activeView ?? "dashboard",
    density: VALID_DENSITIES.has(overrides.density) ? overrides.density : "bento_cards",
    apartmentCount: Number(overrides.apartmentCount ?? 0),
    countryCode: overrides.countryCode ?? "GR",
    baseCurrency: overrides.baseCurrency ?? "EUR",
    reportingCurrency: overrides.reportingCurrency ?? "EUR",
    hasOilTank: Boolean(overrides.hasOilTank),
    enabledModules: Array.isArray(overrides.enabledModules) ? [...overrides.enabledModules] : [],
    navigationItems: Array.isArray(overrides.navigationItems) ? [...overrides.navigationItems] : [],
    workspaceSwitcher: overrides.workspaceSwitcher ?? null,
    accessibility: defaultPrefs,
    authenticated: overrides.authenticated ?? null,
    context: null,
  };
}
function prefsEqual(a, b) {
  if (!a || !b) {
    return false;
  }
  return (
    a.theme_mode === b.theme_mode &&
    a.accent_preset === b.accent_preset &&
    a.accent_custom_hex === b.accent_custom_hex &&
    a.font_scale_pct === b.font_scale_pct &&
    a.ui_language === b.ui_language &&
    a.text_direction === b.text_direction
  );
}
/**
 * Create a reactive global UI state store backed by an `EventTarget` bus
 * that also broadcasts `CustomEvent`s (`periodChanged`, `roleChanged`, etc.) on `window`.
 *
 * @param {Record<string, unknown>} [initialOverrides]
 */
export function createStore(initialOverrides = {}) {
  const bus = new EventTarget();
  const storageRef = initialOverrides.storage;
  const rootRef = initialOverrides.root;
  const winRef = initialOverrides.window ?? globalThis.window ?? null;
  let state = createInitialState(initialOverrides);
  function snapshot() {
    return {
      ...state,
      enabledModules: [...state.enabledModules],
      navigationItems: [...state.navigationItems],
      organizationSwitcher: state.organizationSwitcher
        ? { ...state.organizationSwitcher, organizations: [...state.organizationSwitcher.organizations] }
        : null,
      accessibility: { ...state.accessibility },
    };
  }
  function emit(eventName, detail) {
    const EventCtor = globalThis.CustomEvent || Event;
    const busEvent = new EventCtor(eventName, { detail });
    bus.dispatchEvent(busEvent);
    if (winRef && typeof winRef.dispatchEvent === "function" && winRef !== bus) {
      winRef.dispatchEvent(new EventCtor(eventName, { detail }));
    }
  }
  function on(eventName, handler) {
    if (typeof handler !== "function") {
      return () => {};
    }
    bus.addEventListener(eventName, handler);
    return () => bus.removeEventListener(eventName, handler);
  }
  function off(eventName, handler) {
    bus.removeEventListener(eventName, handler);
  }

  function subscribe(listener) {
    const events = [
      "periodChanged",
      "buildingChanged",
      "roleChanged",
      "viewChanged",
      "densityChanged",
      "accessibilityChanged",
      "contextUpdated",
    ];
    const unsubs = events.map((name) => on(name, (ev) => listener(ev.type, ev.detail, snapshot())));
    return () => unsubs.forEach((u) => u());
  }

  function setPeriod(year, month, { silent = false } = {}) {
    const nextYear = Number(year);
    const nextMonth = Number(month);
    if (!Number.isInteger(nextYear) || nextYear < 1900 || nextYear > 2200) {
      return false;
    }
    if (!Number.isInteger(nextMonth) || nextMonth < 1 || nextMonth > 12) {
      return false;
    }
    if (state.year === nextYear && state.month === nextMonth) {
      return false;
    }
    const previousYear = state.year;
    const previousMonth = state.month;
    state = { ...state, year: nextYear, month: nextMonth };
    if (!silent) {
      emit("periodChanged", {
        year: nextYear,
        month: nextMonth,
        previousYear,
        previousMonth,
      });
    }
    return true;
  }

  function setBuilding(buildingUuid, buildingName = null, { silent = false } = {}) {
    const nextUuid = buildingUuid ? String(buildingUuid).trim() || null : null;
    const nextName = buildingName !== null && buildingName !== undefined ? String(buildingName) : state.buildingName;
    if (state.buildingUuid === nextUuid && state.buildingName === nextName) {
      return false;
    }
    const previousBuildingUuid = state.buildingUuid;
    const uuidChanged = previousBuildingUuid !== nextUuid;
    state = {
      ...state,
      buildingUuid: nextUuid,
      buildingName: nextUuid ? nextName : null,
    };
    if (!silent && uuidChanged) {
      emit("buildingChanged", {
        buildingUuid: state.buildingUuid,
        buildingName: state.buildingName,
        previousBuildingUuid,
      });
    }
    return uuidChanged;
  }

  function setActiveRole(role, extra = {}, { silent = false } = {}) {
    const nextRole = role ? String(role).trim() || null : null;
    const previousRole = state.activeRole;
    const changed = previousRole !== nextRole;
    state = {
      ...state,
      activeRole: nextRole,
      shellType: extra.shellType ?? state.shellType,
      shellUrl: extra.shellUrl ?? state.shellUrl,
    };
    if (!silent && changed) {
      emit("roleChanged", {
        activeRole: state.activeRole,
        previousRole,
        shellType: state.shellType,
        shellUrl: state.shellUrl,
      });
    }
    return changed;
  }

  function setOrganizationSwitcher(switcher) {
    const nextSwitcher = switcher && typeof switcher === "object"
      ? {
          can_manage_platform_orgs: switcher.can_manage_platform_orgs === true,
          active_organization_uuid: switcher.active_organization_uuid ?? null,
          organizations: Array.isArray(switcher.organizations) ? switcher.organizations.map((org) => ({ ...org })) : [],
        }
      : null;
    state = { ...state, organizationSwitcher: nextSwitcher };
    return nextSwitcher;
  }

  function setView(viewId, { silent = false } = {}) {
    const nextView = viewId ? String(viewId).trim() : "";
    if (!nextView || state.activeView === nextView) {
      return false;
    }
    const previousView = state.activeView;
    state = { ...state, activeView: nextView };
    if (!silent) {
      emit("viewChanged", { view: nextView, previousView });
    }
    return true;
  }

  function setDensity(density, { silent = false } = {}) {
    if (!VALID_DENSITIES.has(density) || state.density === density) {
      return false;
    }
    const previousDensity = state.density;
    state = { ...state, density };
    if (!silent) {
      emit("densityChanged", { density, previousDensity });
    }
    return true;
  }

  function setAccessibility(prefs, { persistCache = true, silent = false, syncLocale = false } = {}) {
    const merged = normalizePrefsPayload({ ...state.accessibility, ...(prefs || {}) });
    if (!merged) {
      return state.accessibility;
    }
    const applied = applyAccessibilityPreferences(merged, rootRef);
    const normalized = {
      theme_mode: applied.themeMode,
      accent_preset: applied.accentPreset,
      accent_custom_hex: applied.accentCustomHex,
      font_scale_pct: applied.fontScalePct,
      ui_language: applied.lang || merged.ui_language,
      text_direction: applied.dir,
    };
    if (persistCache) {
      saveCachedAccessibilityPreferences(normalized, storageRef);
    }
    const changed = !prefsEqual(state.accessibility, normalized);
    state = { ...state, accessibility: normalized };

    if (syncLocale) {
      setLanguage(normalized.ui_language, { hydrate: false }).catch(() => {});
    }
    if (!silent && changed) {
      emit("accessibilityChanged", { accessibility: { ...normalized } });
    }
    return { ...normalized };
  }

  function applyUiContext(ctx, { silent = false } = {}) {
    if (!ctx || typeof ctx !== "object") {
      return snapshot();
    }
    const prevRole = state.activeRole;
    const prevBuilding = state.buildingUuid;
    const prevAccessibility = state.accessibility;

    const nextAccessibility = ctx.accessibility
      ? setAccessibility(ctx.accessibility, { persistCache: true, silent: true })
      : state.accessibility;

    state = {
      ...state,
      organizationUuid: ctx.organization_uuid ?? state.organizationUuid,
      userUuid: ctx.user_uuid ?? state.userUuid,
      activeRole: ctx.active_role ?? state.activeRole,
      isMagicLink: Boolean(ctx.is_magic_link),
      shellType: ctx.shell_type ?? state.shellType,
      shellUrl: ctx.shell_url ?? state.shellUrl,
      buildingUuid: ctx.building_uuid ?? state.buildingUuid,
      buildingName: ctx.building_name ?? state.buildingName,
      density: VALID_DENSITIES.has(ctx.density) ? ctx.density : state.density,
      apartmentCount: Number(ctx.apartment_count ?? state.apartmentCount ?? 0),
      countryCode: ctx.country_code ?? state.countryCode,
      baseCurrency: ctx.base_currency ?? state.baseCurrency,
      reportingCurrency: ctx.reporting_currency ?? state.reportingCurrency,
      hasOilTank: Boolean(ctx.has_oil_tank),
      enabledModules: Array.isArray(ctx.enabled_modules) ? [...ctx.enabled_modules] : [],
      navigationItems: Array.isArray(ctx.navigation_items) ? [...ctx.navigation_items] : [],
      workspaceSwitcher: ctx.workspace_switcher ?? null,
      accessibility: nextAccessibility,
      authenticated: true,
      context: ctx,
    };

    if (!silent) {
      if (prevRole !== state.activeRole) {
        emit("roleChanged", {
          activeRole: state.activeRole,
          previousRole: prevRole,
          shellType: state.shellType,
          shellUrl: state.shellUrl,
          context: ctx,
        });
      }
      if (prevBuilding !== state.buildingUuid) {
        emit("buildingChanged", {
          buildingUuid: state.buildingUuid,
          buildingName: state.buildingName,
          previousBuildingUuid: prevBuilding,
        });
      }
      if (!prefsEqual(prevAccessibility, nextAccessibility)) {
        emit("accessibilityChanged", { accessibility: { ...nextAccessibility } });
      }
      emit("contextUpdated", { context: ctx, state: snapshot() });
    }
    return snapshot();
  }

  function resetSession({ silent = false } = {}) {
    state = {
      ...state,
      organizationUuid: null,
      userUuid: null,
      activeRole: null,
      isMagicLink: false,
      shellType: null,
      shellUrl: null,
      buildingUuid: null,
      buildingName: null,
      enabledModules: [],
      navigationItems: [],
      workspaceSwitcher: null,
      organizationSwitcher: null,
      authenticated: false,
      context: null,
    };
    if (!silent) {
      emit("contextUpdated", { context: null, state: snapshot() });
    }
  }

  return {
    getState: snapshot,
    getPeriod: () => ({ year: state.year, month: state.month }),
    setPeriod,
    setBuilding,
    setActiveRole,
    setOrganizationSwitcher,
    setView,
    setDensity,
    setAccessibility,
    applyUiContext,
    resetSession,
    on,
    off,
    subscribe,
    emit,
  };
}

// Immediately apply cached accessibility attributes on module import to prevent FOUC.
hydrateCachedAccessibilityPreferences();

export const store = createStore();
