/**
 * Koinohrista v2 — Settings & IAM Administration Orchestrator (Vanilla ES6+).
 * Zero Dead UI (capabilities-gated tabs), SaaS read-only banner (`expired`/`suspended`),
 * and lazy-delegated rendering of Profile/2FA, PDF Templates, and IAM tabs.
 */

import { ApiError, fetchSettingsContext } from "../core/api.js";
import { onLanguageChange, t } from "../core/i18n.js";
import { createEl, renderSkeleton, setChildren } from "../core/ui_primitives.js";
import { renderSettingsIamTab } from "./_settings_iam_tab.js";
import { renderSettingsPlatformTab } from "./_settings_platform_tab.js";
import { renderSettingsProfileTab } from "./_settings_profile_tab.js";
import { renderSettingsTemplatesTab } from "./_settings_templates_tab.js";

function getAvailableTabs(ctx) {
  const caps = ctx?.capabilities || {};
  const tabs = [{ id: "profile", labelKey: "settings.tab_profile", guideId: "settings-tab-profile" }];
  if (caps.can_edit_notice_template || caps.can_edit_receipt_template) {
    tabs.push({ id: "templates", labelKey: "settings.tab_templates", guideId: "settings-tab-templates" });
  }
  if (caps.can_manage_org_users === true) {
    tabs.push({ id: "iam", labelKey: "settings.tab_iam", guideId: "settings-tab-iam" });
  }
  if (caps.can_manage_platform_orgs === true) {
    tabs.push({ id: "platform", labelKey: "settings.tab_platform", guideId: "settings-tab-platform" });
  }
  return tabs;
}

export async function mount({ root, store }) {
  let destroyed = false;
  let activeController = null;
  let activeTab = "profile";
  let tabCleanup = null;
  let currentCtx = null;

  const dialogHost = globalThis.document?.body || root;

  function clearTab() {
    if (typeof tabCleanup === "function") {
      try {
        tabCleanup();
      } catch {
        // Ignore cleanup errors on tab switch.
      }
      tabCleanup = null;
    }
  }

  function renderActiveTab(tabHost, ctx) {
    clearTab();
    const isReadOnly = ctx?.subscription_status === "expired" || ctx?.subscription_status === "suspended";
    if (activeTab === "templates") {
      tabCleanup = renderSettingsTemplatesTab({ host: tabHost, ctx, dialogHost, isReadOnly });
      return;
    }
    if (activeTab === "iam") {
      tabCleanup = renderSettingsIamTab({ host: tabHost, ctx, dialogHost, isReadOnly, onRefresh: load });
      return;
    }
    if (activeTab === "platform") {
      tabCleanup = renderSettingsPlatformTab({ host: tabHost, ctx, dialogHost, onRefresh: load });
      return;
    }
    tabCleanup = renderSettingsProfileTab({ host: tabHost, ctx, store, dialogHost, isReadOnly, onRefresh: load });
  }

  function renderShell(ctx) {
    const tabs = getAvailableTabs(ctx);
    if (!tabs.some((tab) => tab.id === activeTab)) {
      activeTab = tabs[0].id;
    }
    const isReadOnly = ctx?.subscription_status === "expired" || ctx?.subscription_status === "suspended";
    const tabHost = createEl("div", { id: "settings-tab-host", className: "stack", role: "tabpanel" });
    const tabButtons = tabs.map((tab) => {
      const isSelected = tab.id === activeTab;
      return createEl("button", {
        type: "button",
        role: "tab",
        className: "page-tab",
        "aria-selected": isSelected ? "true" : "false",
        "data-guide-id": tab.guideId,
        text: t(tab.labelKey),
        onClick: () => {
          if (activeTab === tab.id) return;
          activeTab = tab.id;
          renderShell(currentCtx);
        },
      });
    });

    const nodes = [
      createEl("header", { className: "page-header" }, [
        createEl("div", { className: "page-header-main" }, [createEl("h1", { text: t("settings.title") })]),
      ]),
    ];
    if (isReadOnly) {
      nodes.push(
        createEl("div", {
          className: "alert alert-warning",
          role: "status",
          "data-guide-id": "settings-readonly-banner",
          text: t("settings.readonly_banner"),
        }),
      );
    }
    nodes.push(
      createEl("div", { className: "page-tabs", role: "tablist", "data-guide-id": "settings-tabs" }, tabButtons),
      tabHost,
    );

    setChildren(root, [createEl("div", { className: "stack", "data-guide-id": "settings-root" }, nodes)]);
    renderActiveTab(tabHost, ctx);
  }

  async function load() {
    if (destroyed) return;
    activeController?.abort();
    activeController = new AbortController();
    clearTab();
    renderSkeleton(root, 3, "card");

    const buildingUuid = store.getState().buildingUuid || undefined;
    try {
      const ctx = await fetchSettingsContext(
        { params: buildingUuid ? { building_uuid: buildingUuid } : null },
        { signal: activeController.signal },
      );
      if (destroyed) return;
      currentCtx = ctx;
      renderShell(ctx);
    } catch (err) {
      if (destroyed || err?.name === "AbortError") return;
      const msg = err instanceof ApiError && err.userMessage ? err.userMessage : t("errors.unknown_error");
      setChildren(root, [createEl("div", { className: "alert alert-danger", role: "alert", text: msg })]);
    }
  }

  let prevBuildingUuid = store.getState().buildingUuid;
  let prevRole = store.getState().activeRole;
  const unsubStore = store.subscribe((nextState) => {
    if (destroyed) return;
    if (nextState.buildingUuid !== prevBuildingUuid || nextState.activeRole !== prevRole) {
      prevBuildingUuid = nextState.buildingUuid;
      prevRole = nextState.activeRole;
      void load();
    }
  });
  const unsubLang = onLanguageChange(() => {
    if (!destroyed && currentCtx) renderShell(currentCtx);
  });

  await load();

  return () => {
    destroyed = true;
    activeController?.abort();
    clearTab();
    unsubStore();
    unsubLang();
  };
}
