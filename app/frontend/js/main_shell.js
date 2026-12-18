/**
 * Koinohrista v2 — Main Workspace Shell Orchestrator (Vanilla ES6+ Modules).
 * Coordinates workspace context, navigation, shell events, and lazy views.
 */
import {
  ApiError,
  fetchPlatformOrganizations,
  fetchUiContext,
  login,
  logout,
  setUnauthorizedHandler,
  switchOrganization,
  switchWorkspace,
  withButtonLock,
} from "./core/api.js";
import { getLanguage, hydrateDom, onLanguageChange, setLanguage, t } from "./core/i18n.js";
import { store } from "./core/store.js";
import { closeDialog, createEl, renderSkeleton, setChildren, setupDialog, showToast } from "./core/ui_primitives.js";
import { renderFabActionMenu } from "./_fab_action_menu.js";
import { bindGlobalNumericAndCurrencyEnhancements } from "./_shell_enhancements.js";
import {
  BUILDING_STORAGE_KEY,
  bindAccessibilityEvents,
  getShellDomRefs,
  populatePeriodControls,
  renderBuildingSelector,
  renderNavigation,
  renderOrganizationSwitcher,
  renderWorkspaceSwitcher,
  resolveInitialBuildingUuid,
  routeToViewId,
  setStorageItem,
  showLoginPrompt,
  submitLoginWithLock,
  syncAccessibilityControls,
  syncBuildingQueryParam,
  updateNavActiveState,
  viewIdToHash,
} from "./_shell_controls.js";
let activeViewCleanup = null;
let activeViewRequestId = 0;
let initialized = false;
let ingestionDrawerCtrl = null;
function resolveAvailableViewId(ctx, requestedViewId) {
  const items = Array.isArray(ctx?.navigation_items) ? ctx.navigation_items : [];
  const hashItems = items.filter((it) => !it.route || it.route.startsWith("#"));
  if (hashItems.some((it) => it.id === requestedViewId)) {
    return requestedViewId;
  }
  return hashItems[0]?.id || "dashboard";
}
function renderViewPlaceholder(refs, { titleKey, descKey, ctaLabelKey = null, onCta = null }) {
  if (!refs.viewRoot) return;
  const children = [
    createEl("h1", { text: t(titleKey) }),
    createEl("p", { className: "text-secondary", text: t(descKey) }),
  ];
  if (ctaLabelKey && typeof onCta === "function") {
    children.push(createEl("div", { className: "row" }, [
      createEl("button", { type: "button", className: "btn btn-primary", text: t(ctaLabelKey), onClick: onCta }),
    ]));
  }
  setChildren(refs.viewRoot, [createEl("section", { className: "card stack" }, children)]);
}
async function loadAndMountView(refs, viewId) {
  if (!refs.viewRoot) {
    return;
  }
  const state = store.getState();
  const resolvedId = resolveAvailableViewId(state.context, viewId);
  if (!/^[a-z0-9_]+$/.test(resolvedId)) {
    return;
  }
  store.setView(resolvedId);
  updateNavActiveState(refs, resolvedId);
  if (typeof activeViewCleanup === "function") {
    try {
      activeViewCleanup();
    } catch {
      // Ignore cleanup errors from outgoing views.
    }
    activeViewCleanup = null;
  }
  if (!state.buildingUuid && ["dashboard", "tasks", "units", "leases", "ingestion", "expenses", "common_charges", "payments", "reports"].includes(resolvedId)) {
    const canCreate = Boolean(state.context?.can_create_building);
    renderViewPlaceholder(refs, {
      titleKey: `nav.${resolvedId}`,
      descKey: "topbar.select_building_hint",
      ctaLabelKey: canCreate ? "building.create_first_cta" : null,
      onCta: canCreate
        ? () => {
            globalThis.location.hash = "#building";
          }
        : null,
    });
    return;
  }
  const requestId = ++activeViewRequestId;
  renderSkeleton(refs.viewRoot, 3, "card");
  try {
    const viewMod = await import(`./views/${resolvedId}.js`);
    if (requestId !== activeViewRequestId) {
      return;
    }
    const mountFn = typeof viewMod.mount === "function" ? viewMod.mount : viewMod.default;
    if (typeof mountFn !== "function") {
      renderViewPlaceholder(refs, {
        titleKey: `nav.${resolvedId}`,
        descKey: "nav.view_unavailable_desc",
      });
      return;
    }
    const cleanup = await mountFn({
      root: refs.viewRoot,
      store,
      context: store.getState(),
      navigate: (targetViewId) => {
        globalThis.location.hash = viewIdToHash(targetViewId);
      },
    });
    if (requestId !== activeViewRequestId) {
      if (typeof cleanup === "function") {
        cleanup();
      }
      return;
    }
    activeViewCleanup = typeof cleanup === "function" ? cleanup : null;
  } catch {
    if (requestId !== activeViewRequestId) {
      return;
    }
    renderViewPlaceholder(refs, {
      titleKey: "nav.view_unavailable_title",
      descKey: "nav.view_unavailable_desc",
    });
  }
}
async function applyContextAndRender(refs, ctx, requestedViewId) {
  if (!ctx) {
    return;
  }
  if (ctx.shell_url && ctx.shell_url !== "/") {
    globalThis.location.assign(ctx.shell_url);
    return;
  }
  const targetLang = ctx.accessibility?.ui_language;
  if (targetLang && targetLang !== getLanguage()) {
    await setLanguage(targetLang, { hydrate: true });
    populatePeriodControls(refs);
  }
  store.applyUiContext(ctx);
  await resolveOrganizationSwitcher(ctx);
  if (ctx.building_uuid) {
    setStorageItem(BUILDING_STORAGE_KEY, ctx.building_uuid);
    syncBuildingQueryParam(ctx.building_uuid);
  }
  if (refs.logoutBtn) {
    refs.logoutBtn.hidden = false;
  }
  renderBuildingSelector(refs, ctx);
  renderOrganizationSwitcher(refs, store.getState().organizationSwitcher);
  renderWorkspaceSwitcher(refs, ctx);
  syncAccessibilityControls(refs, store.getState().accessibility);
  const viewId = resolveAvailableViewId(ctx, requestedViewId);
  renderNavigation(refs, ctx, viewId, (id) => loadAndMountView(refs, id));
  renderFabActionMenu(refs, store);
  await loadAndMountView(refs, viewId);
}
async function resolveOrganizationSwitcher(ctx) {
  try {
    const response = await fetchPlatformOrganizations();
    const organizations = Array.isArray(response?.organizations) ? response.organizations.filter((org) => org?.is_active !== false) : [];
    store.setOrganizationSwitcher({
      can_manage_platform_orgs: true,
      active_organization_uuid: ctx.organization_uuid,
      organizations,
    });
  } catch (err) {
    store.setOrganizationSwitcher(null);
    if (err instanceof ApiError && (err.isNotFound || err.isForbidden)) {
      return;
    }
    showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), {
      variant: "danger",
    });
  }
}
async function loadContextAndBoot(refs) {
  const requestedView = routeToViewId(globalThis.location?.hash);
  let buildingUuid = resolveInitialBuildingUuid();
  if (refs.viewRoot) {
    renderSkeleton(refs.viewRoot, 3, "card");
  }
  try {
    let ctx;
    try {
      ctx = await fetchUiContext({ buildingUuid, screen: requestedView });
    } catch (err) {
      if (err instanceof ApiError && err.isNotFound && buildingUuid) {
        setStorageItem(BUILDING_STORAGE_KEY, null);
        syncBuildingQueryParam(null);
        buildingUuid = null;
        ctx = await fetchUiContext({ buildingUuid: null, screen: requestedView });
      } else {
        throw err;
      }
    }
    await applyContextAndRender(refs, ctx, requestedView);
  } catch (err) {
    if (err instanceof ApiError && err.isAuthError) {
      if (refs.viewRoot) setChildren(refs.viewRoot, []);
      showLoginPrompt(refs);
      return;
    }
    if (err instanceof ApiError && err.isSubscriptionRequired) {
      showToast(err.userMessage, { variant: "warning" });
      return;
    }
    showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), { variant: "danger" });
  }
}
function bindShellEvents(refs) {
  setUnauthorizedHandler(() => {
    ingestionDrawerCtrl?.close();
    store.resetSession();
    if (refs.logoutBtn) {
      refs.logoutBtn.hidden = true;
    }
    showLoginPrompt(refs, t("auth.session_expired"));
  });
  if (refs.loginDialog) {
    setupDialog(refs.loginDialog, { closeOnBackdrop: false });
    refs.loginDialog.addEventListener("cancel", (event) => {
      if (!store.getState().authenticated) {
        event.preventDefault();
      }
    });
  }
  refs.loginForm?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const email = refs.loginEmail?.value.trim() || "";
    const password = refs.loginPassword?.value || "";
    if (!email || !password) {
      return;
    }
    await submitLoginWithLock(refs, async () => {
      if (refs.loginErrorAlert) {
        refs.loginErrorAlert.hidden = true;
      }
      try {
        const result = await login({ email, password });
        if (refs.loginPassword) {
          refs.loginPassword.value = "";
        }
        closeDialog(refs.loginDialog, "authenticated");
        if (result?.shell_url && result.shell_url !== "/") {
          globalThis.location.assign(result.shell_url);
          return;
        }
        await loadContextAndBoot(refs);
      } catch (err) {
        if (refs.loginErrorAlert) {
          refs.loginErrorAlert.textContent =
            err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
          refs.loginErrorAlert.hidden = false;
        }
      }
    });
  });
  refs.logoutBtn?.addEventListener("click", () => {
    ingestionDrawerCtrl?.close();
    withButtonLock(refs.logoutBtn, async () => {
      try {
        await logout();
      } finally {
        store.resetSession();
        if (refs.logoutBtn) {
          refs.logoutBtn.hidden = true;
        }
        if (refs.switcherWrap) {
          refs.switcherWrap.hidden = true;
        }
        if (refs.viewRoot) {
          setChildren(refs.viewRoot, []);
        }
        showLoginPrompt(refs);
      }
    });
  });
  const onPeriodInput = () => {
    store.setPeriod(Number(refs.yearSelect?.value), Number(refs.monthSelect?.value));
  };
  refs.monthSelect?.addEventListener("change", onPeriodInput);
  refs.yearSelect?.addEventListener("change", onPeriodInput);
  refs.buildingSelect?.addEventListener("change", async () => {
    const nextBuildingUuid = refs.buildingSelect?.value || null;
    if (!nextBuildingUuid || nextBuildingUuid === store.getState().buildingUuid) {
      return;
    }
    setStorageItem(BUILDING_STORAGE_KEY, nextBuildingUuid);
    syncBuildingQueryParam(nextBuildingUuid);
    await loadContextAndBoot(refs);
  });
  refs.topbarControls?.addEventListener("change", async (event) => {
    if (event.target !== refs.organizationSwitcherSelect) {
      return;
    }
    const targetOrganizationUuid = refs.organizationSwitcherSelect?.value;
    const state = store.getState();
    if (!targetOrganizationUuid || targetOrganizationUuid === state.organizationUuid) {
      return;
    }
    try {
      await switchOrganization(targetOrganizationUuid);
      setStorageItem(BUILDING_STORAGE_KEY, null);
      syncBuildingQueryParam(null);
      store.setBuilding(null);
      globalThis.window?.dispatchEvent(new globalThis.CustomEvent("buildingContextRefreshRequested", {
        detail: { buildingUuid: null },
      }));
    } catch (err) {
      if (refs.organizationSwitcherSelect) refs.organizationSwitcherSelect.value = state.organizationUuid || "";
      showToast(err instanceof ApiError ? err.userMessage : t("errors.forbidden"), { variant: "danger" });
    }
  });
  refs.switcherSelect?.addEventListener("change", async () => {
    const targetRole = refs.switcherSelect?.value;
    const state = store.getState();
    if (!targetRole || targetRole === state.activeRole) {
      return;
    }
    try {
      const nextCtx = await switchWorkspace({
        targetRole,
        buildingUuid: state.buildingUuid,
        screen: state.activeView,
      });
      await applyContextAndRender(refs, nextCtx, state.activeView);
    } catch (err) {
      if (refs.switcherSelect && state.activeRole) {
        refs.switcherSelect.value = state.activeRole;
      }
      showToast(err instanceof ApiError ? err.userMessage : t("errors.forbidden"), {
        variant: "danger",
      });
    }
  });
  refs.guideBtn?.addEventListener("click", () => {
    const nextActive = refs.guideBtn?.getAttribute("aria-pressed") !== "true";
    refs.guideBtn?.setAttribute("aria-pressed", String(nextActive));
    globalThis.window?.dispatchEvent(
      new globalThis.CustomEvent("guideToggleRequested", { detail: { active: nextActive } }),
    );
  });
  refs.fabQuickAction?.addEventListener("click", () => {
    if (!refs.fabQuickAction?.hasAttribute("popovertarget") && refs.fabActionPopover) {
      if (refs.fabActionPopover.matches?.(":popover-open")) {
        refs.fabActionPopover.hidePopover?.();
      } else {
        refs.fabActionPopover.showPopover?.();
      }
    }
  });
  bindAccessibilityEvents(refs, () => {
    const state = store.getState();
    if (state.context) {
      renderBuildingSelector(refs, state.context);
      renderOrganizationSwitcher(refs, state.organizationSwitcher);
      renderWorkspaceSwitcher(refs, state.context);
      renderNavigation(refs, state.context, state.activeView, (id) => loadAndMountView(refs, id));
    }
  });
  globalThis.window?.addEventListener("hashchange", () => {
    if (store.getState().authenticated) {
      loadAndMountView(refs, routeToViewId(globalThis.location.hash));
    }
  });
  globalThis.window?.addEventListener("buildingContextRefreshRequested", async (event) => {
    const nextBuildingUuid = event?.detail?.buildingUuid || null;
    if (nextBuildingUuid) {
      setStorageItem(BUILDING_STORAGE_KEY, nextBuildingUuid);
      syncBuildingQueryParam(nextBuildingUuid);
    }
    await loadContextAndBoot(refs);
  });
  globalThis.window?.addEventListener("ingestionReviewRequested", async (event) => {
    event.preventDefault();
    const detail = event.detail || {};
    if (!detail.job) {
      return;
    }
    try {
      const mod = await import("./views/_ingestion_drawer.js");
      if (!ingestionDrawerCtrl) {
        const host = refs.shellDialogHost || globalThis.document?.body;
        if (!host) {
          return;
        }
        ingestionDrawerCtrl = mod.createIngestionDrawerController({ hostContainer: host, store });
      }
      ingestionDrawerCtrl.open(detail);
    } catch (err) {
      showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), {
        variant: "danger",
      });
    }
  });
  globalThis.window?.addEventListener("subscriptionRequired", (event) => {
    showToast(event?.detail?.message || t("errors.subscription_required"), { variant: "warning" });
  });
  onLanguageChange(() => {
    populatePeriodControls(refs);
    renderOrganizationSwitcher(refs, store.getState().organizationSwitcher);
    ingestionDrawerCtrl?.rerenderLocale();
  });
}

/**
 * Initialize and mount the Main Workspace Shell.
 */
export async function initMainShell() {
  if (initialized || !globalThis.document) {
    return;
  }
  initialized = true;
  const refs = getShellDomRefs();
  const initialLang = store.getState().accessibility?.ui_language || "el";
  await setLanguage(initialLang, { hydrate: false });
  hydrateDom(globalThis.document);
  populatePeriodControls(refs);
  syncAccessibilityControls(refs, store.getState().accessibility);
  bindShellEvents(refs);
  bindGlobalNumericAndCurrencyEnhancements();
  await loadContextAndBoot(refs);
}
if (globalThis.document) {
  if (globalThis.document.readyState === "loading") {
    globalThis.document.addEventListener("DOMContentLoaded", () => {
      initMainShell();
    });
  } else {
    initMainShell();
  }
}
