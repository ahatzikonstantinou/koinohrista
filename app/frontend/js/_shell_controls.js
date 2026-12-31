/**
 * Koinohrista v2 — Main Workspace Shell Controls & UI Bindings.
 * Cohesive internal module imported by `./main_shell.js` (unidirectional DAG).
 */
import { ApiError, patchUiPreferences, updateActiveRoles, withButtonLock } from "./core/api.js";
import { getLanguage, setLanguage, t } from "./core/i18n.js";
import { store } from "./core/store.js";
import { createEl, openDialog, setChildren, showToast } from "./core/ui_primitives.js";
import {
  ensureMobileHamburgerDrawer,
  populatePeriodControls,
  syncMobileTopbarSummary,
  syncTopbarHeightVar,
} from "./_shell_mobile_nav.js";
export { populatePeriodControls };
export const BUILDING_STORAGE_KEY = "koinohrista.v2.building_uuid";
export const PENDING_QUICK_PAYMENT_KEY = "koinohrista.v2.pending_quick_payment";
export const PENDING_EXPENSE_CREATE_KEY = "koinohrista.v2.pending_expense_create";
const HEX_COLOR_RE = /^#[0-9A-Fa-f]{6}$/;
export function getShellDomRefs(doc = globalThis.document) {
  return {
    buildingSelect: /** @type {HTMLSelectElement | null} */ (doc.getElementById("building-select")),
    monthSelect: /** @type {HTMLSelectElement | null} */ (doc.getElementById("period-month-select")),
    yearSelect: /** @type {HTMLSelectElement | null} */ (doc.getElementById("period-year-select")),
    switcherWrap: doc.getElementById("workspace-switcher-wrap"),
    switcherBtn: /** @type {HTMLButtonElement | null} */ (doc.getElementById("workspace-roles-btn")),
    switcherSummary: doc.getElementById("workspace-roles-summary"),
    switcherPopover: doc.getElementById("workspace-roles-popover"),
    switcherPopoverBody: doc.getElementById("workspace-roles-popover-body"),
    topbarControls: doc.querySelector(".topbar-controls"),
    organizationSwitcherWrap: doc.getElementById("organization-switcher-wrap"),
    organizationSwitcherSelect:
      /** @type {HTMLSelectElement | null} */ (doc.getElementById("organization-switcher-select")),
    guideBtn: /** @type {HTMLButtonElement | null} */ (doc.getElementById("guide-toggle-btn")),
    logoutBtn: /** @type {HTMLButtonElement | null} */ (doc.getElementById("logout-btn")),
    sidebarNav: doc.getElementById("sidebar-nav"),
    mobileNav: doc.getElementById("mobile-nav"),
    mobileMorePopover: doc.getElementById("mobile-more-popover"),
    mobileMoreNav: doc.getElementById("mobile-more-nav"),
    fabQuickAction: /** @type {HTMLButtonElement | null} */ (doc.getElementById("fab-quick-action")),
    fabActionPopover: doc.getElementById("fab-action-popover"),
    fabActionMenu: doc.getElementById("fab-action-menu"),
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
  const cleaned = String(rawHash || "").split("?", 1)[0].replace(/^#/, "").trim().toLowerCase();
  return cleaned ? cleaned.replace(/-/g, "_") : "dashboard";
}

export function renderBuildingSelector(refs, ctx) {
  if (!refs.buildingSelect) {
    return;
  }
  if (ctx?.building_uuid) {
    const list = Array.isArray(ctx.buildings) && ctx.buildings.length > 0
      ? ctx.buildings
      : [{ public_uuid: ctx.building_uuid, name: ctx.building_name || ctx.building_uuid }];
    const opts = list.map((b) => createEl("option", { value: b.public_uuid, text: b.name }));
    setChildren(refs.buildingSelect, opts);
    refs.buildingSelect.value = ctx.building_uuid;
    refs.buildingSelect.disabled = false;
  } else {
    setChildren(refs.buildingSelect, [
      createEl("option", { value: "", text: t("topbar.select_building") }),
    ]);
    refs.buildingSelect.value = "";
    refs.buildingSelect.disabled = true;
  }
  syncMobileTopbarSummary(refs);
}
export function renderWorkspaceSwitcher(refs, ctx) {
  if (!refs.switcherWrap || !refs.switcherBtn || !refs.switcherPopover || !refs.switcherPopoverBody) return;
  const switcher = ctx?.workspace_switcher;
  const options = Array.isArray(switcher?.options) ? switcher.options : [];
  if (!switcher?.show || options.length < 2) {
    refs.switcherWrap.hidden = true;
    if (refs.switcherPopover.matches?.(":popover-open")) refs.switcherPopover.hidePopover?.();
    setChildren(refs.switcherPopoverBody, []);
    return;
  }
  if (!refs.switcherPopover.dataset.positionedBound) {
    refs.switcherPopover.dataset.positionedBound = "true";
    refs.switcherPopover.addEventListener("toggle", (ev) => {
      if (ev.newState !== "open" || !refs.switcherBtn) return;
      const rect = refs.switcherBtn.getBoundingClientRect();
      const vw = globalThis.window?.innerWidth || 1024;
      const popW = refs.switcherPopover.getBoundingClientRect().width || Math.min(336, vw - 16);
      const left = Math.max(8, Math.min(rect.right - popW, vw - popW - 8));
      refs.switcherPopover.style.top = `${Math.round(rect.bottom + 6)}px`;
      refs.switcherPopover.style.left = `${Math.round(left)}px`;
      refs.switcherPopover.style.right = "auto";
    });
  }
  const activeList = Array.isArray(switcher.active_roles) && switcher.active_roles.length
    ? switcher.active_roles
    : [switcher.active_role || ctx?.active_role].filter(Boolean);
  const activeSet = new Set(activeList);
  const mgmtOpts = Array.isArray(switcher.management_role_options) && switcher.management_role_options.length
    ? switcher.management_role_options
    : options.filter((o) => o.is_management);
  const portalOpts = Array.isArray(switcher.portal_options) && switcher.portal_options.length
    ? switcher.portal_options
    : options.filter((o) => !o.is_management);
  const activeOpts = options.filter((o) => o.is_active || activeSet.has(o.role));
  const shortLabel = (o) => t(`workspace_switcher.short_${o.role}`, {}, t(o.label_key, {}, o.role));
  const summaryText = activeOpts.length === 0
    ? t("workspace_switcher.label")
    : activeOpts.length <= 2
      ? activeOpts.map(shortLabel).join(" + ")
      : `${shortLabel(activeOpts[0])} + ${shortLabel(activeOpts[1])} (+${activeOpts.length - 2})`;
  const fullSummary = activeOpts.map((o) => t(o.label_key, {}, o.role)).join(" + ");
  if (refs.switcherSummary) refs.switcherSummary.textContent = summaryText;
  const btnTitle = fullSummary ? `${t("workspace_switcher.label")}: ${fullSummary}` : t("workspace_switcher.label");
  refs.switcherBtn.title = btnTitle;
  refs.switcherBtn.setAttribute("aria-label", btnTitle);

  const applyRolesUpdate = async (nextRoles, { closePopover = false } = {}) => {
    for (const ctrl of refs.switcherPopoverBody.querySelectorAll("input, button")) ctrl.disabled = true;
    try {
      const res = await updateActiveRoles(nextRoles);
      if (closePopover && refs.switcherPopover.matches?.(":popover-open")) refs.switcherPopover.hidePopover?.();
      if (res?.shell_url && res.shell_url !== "/") {
        globalThis.location.assign(res.shell_url);
        return;
      }
      globalThis.window?.dispatchEvent(
        new globalThis.CustomEvent("buildingContextRefreshRequested", { detail: { buildingUuid: store.getState().buildingUuid } }),
      );
    } catch (err) {
      renderWorkspaceSwitcher(refs, store.getState().context || ctx);
      showToast(err instanceof ApiError ? err.userMessage : t("errors.forbidden"), { variant: "danger" });
    }
  };

  const sections = [];
  if (mgmtOpts.length > 0) {
    const checkedMgmtCount = mgmtOpts.filter((o) => o.is_active || activeSet.has(o.role)).length;
    const mgmtRows = mgmtOpts.map((opt) => {
      const isChecked = Boolean(opt.is_active || activeSet.has(opt.role));
      const isSoleActive = isChecked && checkedMgmtCount === 1;
      const cb = createEl("input", {
        type: "checkbox",
        name: "workspace_active_role",
        value: opt.role,
        checked: isChecked,
        disabled: isSoleActive,
      });
      cb.addEventListener("change", () => {
        const selected = Array.from(
          refs.switcherPopoverBody.querySelectorAll('input[name="workspace_active_role"]:checked'),
        ).map((el) => el.value);
        if (selected.length === 0) {
          cb.checked = true;
          return;
        }
        applyRolesUpdate(selected);
      });
      return createEl(
        "label",
        { className: "checkbox-field", title: isSoleActive ? t("workspace_switcher.min_one_role_hint") : null },
        [cb, createEl("span", { text: t(opt.label_key, {}, opt.role) })],
      );
    });
    sections.push(
      createEl("div", { className: "workspace-roles-section" }, [
        createEl("h3", { className: "workspace-roles-heading", text: t("workspace_switcher.management_roles_heading") }),
        createEl("p", { className: "field-hint", text: t("workspace_switcher.management_roles_hint") }),
        ...mgmtRows,
      ]),
    );
  }
  if (portalOpts.length > 0) {
    const portalBtns = portalOpts.map((opt) => {
      const isCurrent = Boolean(opt.is_active || activeSet.has(opt.role));
      return createEl(
        "button",
        {
          type: "button",
          className: "btn btn-secondary btn-block workspace-portal-btn",
          "data-portal-role": opt.role,
          disabled: isCurrent,
          onClick: () => applyRolesUpdate([opt.role], { closePopover: true }),
        },
        [createEl("span", { text: t(opt.label_key, {}, opt.role) }), createEl("span", { "aria-hidden": "true", text: isCurrent ? "✓" : "→" })],
      );
    });
    sections.push(
      createEl(
        "div",
        { className: mgmtOpts.length > 0 ? "workspace-roles-section workspace-roles-divider" : "workspace-roles-section" },
        [createEl("h3", { className: "workspace-roles-heading", text: t("workspace_switcher.portals_heading") }), ...portalBtns],
      ),
    );
  }
  setChildren(refs.switcherPopoverBody, sections);
  refs.switcherWrap.hidden = false;
}

export function renderOrganizationSwitcher(refs, switcher) {
  if (!refs.topbarControls) return;
  const organizations = Array.isArray(switcher?.organizations)
    ? switcher.organizations.filter((org) => org?.is_active !== false)
    : [];
  if (switcher?.can_manage_platform_orgs !== true || organizations.length < 2) {
    if (refs.organizationSwitcherWrap) refs.organizationSwitcherWrap.hidden = true;
    return;
  }
  if (!refs.organizationSwitcherWrap || !refs.organizationSwitcherSelect) {
    const label = createEl("label", { className: "sr-only", for: "organization-switcher-select", text: t("settings.platform_name_label") });
    const select = createEl("select", { id: "organization-switcher-select", "aria-label": t("settings.platform_name_label") });
    const wrap = createEl("div", { id: "organization-switcher-wrap", className: "cluster", "data-guide-id": "organization-switcher" }, [label, select]);
    refs.topbarControls.insertBefore(wrap, refs.guideBtn || null);
    refs.organizationSwitcherWrap = wrap;
    refs.organizationSwitcherSelect = select;
  }
  setChildren(
    refs.organizationSwitcherSelect,
    organizations.map((org) => createEl("option", { value: org.organization_uuid, text: org.name || org.organization_uuid })),
  );
  refs.organizationSwitcherSelect.value = switcher.active_organization_uuid || "";
  refs.organizationSwitcherWrap.hidden = false;
}

export function renderNavigation(refs, ctx, activeViewId, onReloadView) {
  syncTopbarHeightVar(refs);
  const items = Array.isArray(ctx?.navigation_items) ? ctx.navigation_items : [];
  const { drawerEl, drawerNavEl } = ensureMobileHamburgerDrawer(refs);
  const sidebarButtons = [];
  const drawerButtons = [];

  for (const item of items) {
    const isActive = item.id === activeViewId;
    const guideId = item.guide_id || "nav-" + item.id.replace(/_/g, "-");
    const label = t(item.label_key, {}, item.id);
    const onSelect = () => {
      if (drawerEl?.open) drawerEl.close();
      if (refs.mobileMorePopover?.matches(":popover-open")) refs.mobileMorePopover.hidePopover();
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
        { type: "button", className: "nav-item", "data-nav-id": item.id, "data-guide-id": guideId, "aria-current": isActive ? "page" : null, onClick: onSelect },
        [createEl("span", { text: label })],
      ),
    );
    drawerButtons.push(
      createEl(
        "button",
        { type: "button", className: "nav-item", "data-nav-id": item.id, "aria-current": isActive ? "page" : null, onClick: onSelect },
        [createEl("span", { text: label })],
      ),
    );
  }

  setChildren(refs.sidebarNav, sidebarButtons);
  if (drawerNavEl) setChildren(drawerNavEl, drawerButtons);
  if (refs.fabQuickAction) {
    const canWrite = items.some((it) => !it.is_read_only && (it.id === "units" || it.id === "payments" || it.id === "common_charges"));
    refs.fabQuickAction.hidden = !canWrite;
  }
}

export function updateNavActiveState(refs, activeViewId) {
  const drawerNavEl = globalThis.document?.getElementById("mobile-drawer-nav");
  for (const container of [refs.sidebarNav, drawerNavEl, refs.mobileNav, refs.mobileMoreNav]) {
    if (!container) continue;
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
  if (!prefs) return;
  const isHighContrast = prefs.theme_mode === "high_contrast";
  if (refs.prefTheme) refs.prefTheme.value = prefs.theme_mode || "light";
  if (refs.prefAccent) {
    refs.prefAccent.value = prefs.accent_preset || "warm";
    refs.prefAccent.disabled = isHighContrast;
  }
  if (refs.prefHcNote) refs.prefHcNote.hidden = !isHighContrast;
  if (refs.prefCustomHexWrap) refs.prefCustomHexWrap.hidden = isHighContrast || prefs.accent_preset !== "custom";
  const hexValue = prefs.accent_custom_hex || "#C2410C";
  if (refs.prefCustomColor) refs.prefCustomColor.value = HEX_COLOR_RE.test(hexValue) ? hexValue : "#C2410C";
  if (refs.prefCustomHex) refs.prefCustomHex.value = hexValue;
  if (refs.prefFontScale) refs.prefFontScale.value = String(prefs.font_scale_pct || 100);
  if (refs.prefLanguage) refs.prefLanguage.value = prefs.ui_language || getLanguage();
}

export function showLoginPrompt(refs, message = "") {
  if (!refs.loginDialog) return;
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
  if (!state.authenticated || state.isMagicLink) return;
  try {
    const updatedCtx = await patchUiPreferences({ ...patch, building_uuid: state.buildingUuid, screen: state.activeView });
    store.applyUiContext(updatedCtx);
    syncAccessibilityControls(refs, updatedCtx.accessibility);
  } catch (err) {
    if (!(err instanceof ApiError && err.isAuthError)) {
      showToast(err instanceof ApiError ? err.userMessage : t("errors.server_error"), { variant: "danger" });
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
