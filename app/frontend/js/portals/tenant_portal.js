import {
  ApiError, fetchTenantPortal, fetchUiContext, login, logout,
  setUnauthorizedHandler, switchWorkspace, upgradeMagicLink, withButtonLock,
} from "../core/api.js";
import { getLanguage, hydrateDom, onLanguageChange, setLanguage, t } from "../core/i18n.js";
import { store } from "../core/store.js";
import { closeDialog, createEl, openDialog, renderSkeleton, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";
import {
  bindAccessibilityEvents,
  getShellDomRefs,
  populatePeriodControls,
  showLoginPrompt,
  submitLoginWithLock,
  syncAccessibilityControls,
} from "../_shell_controls.js";
import {
  renderChargesBreakdown, renderCreditsAndAdvancesCard, renderDocumentsCard,
  renderOilAnchorCard, renderPortalIdentityCard, renderPwaInstallCard,
  renderTrustBanner, renderUpgradeCard,
} from "./_tenant_portal_renderers.js";
import { closeTenantPaymentDialog, renderPaymentInstructionsCard, tenantPaymentAction } from "./_tenant_payment_dialog.js";

let initialized = false;
let activeViewModel = null;
let activeAbortController = null;
let deferredInstallPrompt = null;
let hasUserSelectedPeriod = false;

function getPortalDomRefs(doc = globalThis.document) {
  return {
    ...getShellDomRefs(doc),
    portalRoot: doc.getElementById("portal-root"),
    returnBtn: /** @type {HTMLButtonElement | null} */ (doc.getElementById("return-to-management-btn")),
  };
}

function resolveInitialQueryFilters() {
  const params = new URLSearchParams(globalThis.location?.search || "");
  const rawYear = Number(params.get("year"));
  const rawMonth = Number(params.get("month"));
  return {
    buildingUuid: params.get("building_uuid")?.trim() || null,
    leaseUuid: params.get("lease_uuid")?.trim() || null,
    year: Number.isInteger(rawYear) && rawYear >= 1900 && rawYear <= 2200 ? rawYear : null,
    month: Number.isInteger(rawMonth) && rawMonth >= 1 && rawMonth <= 12 ? rawMonth : null,
  };
}

function isStandalonePwa() {
  const win = globalThis.window;
  if (win && typeof win.matchMedia === "function" && win.matchMedia("(display-mode: standalone)").matches) {
    return true;
  }
  return Boolean(globalThis.navigator && "standalone" in globalThis.navigator && globalThis.navigator.standalone);
}

function syncHeaderButtons(refs, vm) {
  const returnUrl = vm?.workspace_switcher?.return_to_management_url || null;
  if (refs.returnBtn) {
    refs.returnBtn.hidden = !returnUrl;
  }
  if (refs.logoutBtn) {
    refs.logoutBtn.hidden = !vm;
  }
}

function openUpgradeDialog() {
  const doc = globalThis.document;
  if (!doc?.body) return;
  const errAlert = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const emailIn = createEl("input", { type: "email", required: true, autocomplete: "email", placeholder: t("auth.email_placeholder") });
  const passIn = createEl("input", { type: "password", required: true, minLength: "8", autocomplete: "new-password", placeholder: t("auth.password_placeholder") });
  const revokeIn = createEl("input", { type: "checkbox" });
  revokeIn.checked = true;
  const submitBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("tenant_portal.upgrade_submit") });
  const closeBtn = createEl("button", { type: "button", className: "btn btn-ghost", text: t("actions.close") });
  const cancelBtn = createEl("button", { type: "button", className: "btn btn-ghost", text: t("actions.cancel") });
  const form = createEl("form", { className: "stack" }, [
    createEl("div", { className: "dialog-body stack" }, [
      createEl("p", { className: "text-sm text-secondary", text: t("tenant_portal.upgrade_desc") }),
      errAlert,
      createEl("div", { className: "field" }, [createEl("label", { text: t("tenant_portal.upgrade_email") }), emailIn]),
      createEl("div", { className: "field" }, [createEl("label", { text: t("tenant_portal.upgrade_password") }), passIn]),
      createEl("label", { className: "checkbox-row" }, [revokeIn, createEl("span", { text: t("tenant_portal.upgrade_revoke_link") })]),
    ]),
    createEl("div", { className: "dialog-footer" }, [cancelBtn, submitBtn]),
  ]);
  const dlg = createEl("dialog", { id: "portal-upgrade-dialog", "aria-labelledby": "portal-upgrade-title" }, [
    createEl("div", { className: "dialog-header" }, [createEl("h2", { id: "portal-upgrade-title", text: t("tenant_portal.upgrade_title") }), closeBtn]),
    form,
  ]);
  doc.body.appendChild(dlg);
  setupDialog(dlg);
  const cleanup = () => dlg.remove();
  closeBtn.addEventListener("click", () => closeDialog(dlg, "cancel"));
  cancelBtn.addEventListener("click", () => closeDialog(dlg, "cancel"));
  dlg.addEventListener("close", cleanup, { once: true });
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    await withButtonLock(submitBtn, async () => {
      errAlert.hidden = true;
      try {
        const res = await upgradeMagicLink({ email: emailIn.value.trim(), password: passIn.value, revoke_magic_link: revokeIn.checked });
        showToast(t("tenant_portal.upgrade_success"), { variant: "success" });
        closeDialog(dlg, "upgraded");
        globalThis.location.assign(res?.shell_url || "/portal/tenant");
      } catch (err) {
        errAlert.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
        errAlert.hidden = false;
      }
    });
  });
  openDialog(dlg);
}

function renderPortalView(refs, vm) {
  const period = store.getPeriod();
  if (!refs.portalRoot || !vm || period.year !== vm.year || period.month !== vm.month) {
    return;
  }
  const lang = getLanguage();
  const handlePwaPrompt = async () => {
    if (!deferredInstallPrompt) {
      return;
    }
    const promptEvent = deferredInstallPrompt;
    deferredInstallPrompt = null;
    try {
      await promptEvent.prompt();
    } catch {
      // Ignore browser install prompt dismissal errors.
    }
    renderPortalView(refs, activeViewModel);
  };

  setChildren(refs.portalRoot, [
    renderPortalIdentityCard(vm, lang),
    renderTrustBanner(vm, lang),
    renderPaymentInstructionsCard(vm, lang, {
      actionFor: tenantPaymentAction(vm, lang, () => {
        const period = store.getPeriod();
        if (activeViewModel === vm && period.year === vm.year && period.month === vm.month) {
          loadTenantPortalData(refs);
        }
      }),
    }),
    renderChargesBreakdown(vm, lang),
    renderCreditsAndAdvancesCard(vm, lang),
    renderOilAnchorCard(vm),
    renderDocumentsCard(vm, lang),
    renderUpgradeCard(vm, { onOpenUpgrade: openUpgradeDialog }),
    renderPwaInstallCard({
      isStandalone: isStandalonePwa(),
      canPromptInstall: Boolean(deferredInstallPrompt),
      onPromptInstall: handlePwaPrompt,
    }),
  ]);
}

function renderEmptyOrErrorCard(refs, { title, description, onRetry = null }) {
  if (!refs.portalRoot) {
    return;
  }
  setChildren(refs.portalRoot, [
    createEl("section", { className: "card stack" }, [
      createEl("h1", { text: title }),
      createEl("p", { className: "text-secondary", text: description }),
      typeof onRetry === "function"
        ? createEl("div", { className: "cluster" }, [
            createEl("button", {
              type: "button",
              className: "btn btn-primary",
              text: t("actions.retry"),
              onClick: onRetry,
            }),
          ])
        : null,
    ]),
  ]);
}

async function loadTenantPortalData(refs, { useRequestedPeriod = true } = {}) {
  closeTenantPaymentDialog();
  if (activeAbortController) {
    activeAbortController.abort();
  }
  const controller = new AbortController();
  activeAbortController = controller;

  const queryFilters = resolveInitialQueryFilters();
  const period = store.getPeriod();
  const year = useRequestedPeriod ? period.year : queryFilters.year;
  const month = useRequestedPeriod ? period.month : queryFilters.month;

  if (refs.portalRoot) {
    renderSkeleton(refs.portalRoot, 3, "card");
  }

  try {
    const vm = await fetchTenantPortal(
      {
        buildingUuid: activeViewModel?.building_uuid || queryFilters.buildingUuid,
        leaseUuid: activeViewModel?.lease_uuid || queryFilters.leaseUuid,
        year,
        month,
      },
      { signal: controller.signal },
    );
    if (controller.signal.aborted) {
      return;
    }

    activeViewModel = vm;
    store.setView("portal_tenant", { silent: true });
    store.applyUiContext(
      {
        organization_uuid: vm.organization_uuid,
        active_role: vm.active_role,
        is_magic_link: vm.is_magic_link,
        shell_type: "tenant_portal",
        shell_url: "/portal/tenant",
        building_uuid: vm.building_uuid,
        building_name: vm.building_name,
        country_code: vm.country_code,
        base_currency: vm.base_currency,
        reporting_currency: vm.reporting_currency,
        has_oil_tank: vm.has_oil_tank,
        workspace_switcher: vm.workspace_switcher,
        accessibility: vm.accessibility,
      },
      { silent: true },
    );

    const targetLang = store.getState().accessibility?.ui_language;
    if (targetLang && targetLang !== getLanguage()) {
      await setLanguage(targetLang, { hydrate: true });
    }
    if (controller.signal.aborted) return;

    store.setPeriod(vm.year, vm.month, { silent: true });
    populatePeriodControls(refs);
    syncAccessibilityControls(refs, store.getState().accessibility);
    syncHeaderButtons(refs, vm);
    renderPortalView(refs, vm);
  } catch (err) {
    if (err instanceof ApiError && err.isAborted) {
      return;
    }
    if (err instanceof ApiError && err.isAuthError) {
      activeViewModel = null;
      store.resetSession({ silent: true });
      syncHeaderButtons(refs, null);
      if (refs.portalRoot) {
        setChildren(refs.portalRoot, []);
      }
      showLoginPrompt(refs, err.userMessage);
      return;
    }
    if (err instanceof ApiError && err.isNotFound) {
      try {
        const ctx = await fetchUiContext({ screen: "portal_tenant" }, { skipAuthEvent: true });
        if (ctx?.shell_url && ctx.shell_url !== "/portal/tenant") {
          globalThis.location.assign(ctx.shell_url);
          return;
        }
      } catch {
        // Stay on /portal/tenant and render friendly empty state.
      }
      renderEmptyOrErrorCard(refs, {
        title: t("tenant_portal.no_active_tenancy_title"),
        description: t("tenant_portal.no_active_tenancy_desc"),
      });
      return;
    }
    renderEmptyOrErrorCard(refs, {
      title: t("tenant_portal.title"),
      description: err instanceof ApiError ? err.userMessage : t("errors.unknown_error"),
      onRetry: () => loadTenantPortalData(refs, { useRequestedPeriod: hasUserSelectedPeriod }),
    });
  }
}

function bindPortalEvents(refs) {
  setUnauthorizedHandler((err) => {
    closeTenantPaymentDialog();
    activeViewModel = null;
    store.resetSession();
    syncHeaderButtons(refs, null);
    showLoginPrompt(refs, err?.userMessage || t("auth.session_expired"));
  });

  if (refs.loginDialog) {
    setupDialog(refs.loginDialog, { closeOnBackdrop: false });
    refs.loginDialog.addEventListener("cancel", (event) => {
      if (!activeViewModel) {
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
        if (result?.shell_url && result.shell_url !== "/portal/tenant") {
          globalThis.location.assign(result.shell_url);
          return;
        }
        await loadTenantPortalData(refs, { useRequestedPeriod: hasUserSelectedPeriod });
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
    withButtonLock(refs.logoutBtn, async () => {
      try {
        await logout();
      } finally {
        closeTenantPaymentDialog();
        activeViewModel = null;
        store.resetSession();
        syncHeaderButtons(refs, null);
        if (refs.portalRoot) {
          setChildren(refs.portalRoot, []);
        }
        showLoginPrompt(refs);
      }
    });
  });

  refs.returnBtn?.addEventListener("click", () => {
    withButtonLock(refs.returnBtn, async () => {
      const switcher = activeViewModel?.workspace_switcher;
      const targetUrl = switcher?.return_to_management_url;
      if (!targetUrl) {
        return;
      }
      if (switcher?.return_to_management_role && !activeViewModel?.is_magic_link) {
        try {
          const nextCtx = await switchWorkspace({
            targetRole: switcher.return_to_management_role,
            buildingUuid: activeViewModel?.building_uuid || null,
            screen: "dashboard",
          });
          globalThis.location.assign(nextCtx?.shell_url || targetUrl);
          return;
        } catch (err) {
          showToast(err instanceof ApiError ? err.userMessage : t("errors.forbidden"), {
            variant: "danger",
          });
          return;
        }
      }
      globalThis.location.assign(targetUrl);
    });
  });

  const onPeriodSelectChange = () => {
    hasUserSelectedPeriod = true;
    store.setPeriod(Number(refs.yearSelect?.value), Number(refs.monthSelect?.value));
  };
  refs.monthSelect?.addEventListener("change", onPeriodSelectChange);
  refs.yearSelect?.addEventListener("change", onPeriodSelectChange);

  store.on("periodChanged", () => {
    populatePeriodControls(refs);
    loadTenantPortalData(refs, { useRequestedPeriod: true });
  });

  bindAccessibilityEvents(refs, () => {
    if (activeViewModel) {
      loadTenantPortalData(refs, { useRequestedPeriod: true });
    }
  });

  onLanguageChange(() => {
    closeTenantPaymentDialog();
    populatePeriodControls(refs);
    if (activeViewModel) {
      renderPortalView(refs, activeViewModel);
    }
  });

  globalThis.window?.addEventListener("beforeinstallprompt", (event) => {
    event.preventDefault();
    deferredInstallPrompt = event;
    if (activeViewModel) {
      renderPortalView(refs, activeViewModel);
    }
  });
}

/**
 * Initialize and mount the Minimal Tenant Portal Shell (`/portal/tenant`).
 */
export async function initTenantPortal() {
  if (initialized || !globalThis.document) {
    return;
  }
  initialized = true;
  const refs = getPortalDomRefs();
  const initialFilters = resolveInitialQueryFilters();
  if (initialFilters.year && initialFilters.month) {
    hasUserSelectedPeriod = true;
    store.setPeriod(initialFilters.year, initialFilters.month, { silent: true });
  }

  const initialLang = store.getState().accessibility?.ui_language || "el";
  await setLanguage(initialLang, { hydrate: false });
  hydrateDom(globalThis.document);
  populatePeriodControls(refs);
  syncAccessibilityControls(refs, store.getState().accessibility);
  bindPortalEvents(refs);
  await loadTenantPortalData(refs, { useRequestedPeriod: hasUserSelectedPeriod });
}

if (globalThis.document) {
  if (globalThis.document.readyState === "loading") {
    globalThis.document.addEventListener("DOMContentLoaded", () => {
      initTenantPortal();
    });
  } else {
    initTenantPortal();
  }
}
