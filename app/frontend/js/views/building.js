/**
 * Koinohrista v2 — Unified Building View (Vanilla ES6+).
 * Tabs: Building Info (with IBAN 2FA/password step-up <dialog>),
 * Allocation Profiles (`_building_profiles_tab.js`), and
 * Conditional Heating Oil (`_building_oil_tab.js`, only when `has_oil_tank === true`).
 * Preserves active tab and oil sub-tab across period changes.
 */

import {
  ApiError,
  fetchBuildingDetail,
  updateBuilding,
  withButtonLock,
} from "../core/api.js";
import { onLanguageChange, t } from "../core/i18n.js";
import { closeDialog, createEl, renderSkeleton, setChildren, showToast } from "../core/ui_primitives.js";
import {
  buildBuildingFormFields,
  buildJoinByCodeButton,
  createBuildingWithDiscovery,
  createIbanStepUpDialog,
  createNewBuildingDialog,
  dispatchBuildingContextRefresh,
} from "./_building_info_modals.js";
import { renderOilTab } from "./_building_oil_tab.js";
import { renderProfilesTab } from "./_building_profiles_tab.js";
import { renderReserveFundSection } from "./_building_reserve_tab.js";
import { buildPaymentProfileAction, createPaymentProfilesDialog } from "./_payment_profiles.js";

export async function mount({ root, store }) {
  let destroyed = false;
  let activeController = null;
  let activeTab = "info";
  let activeOilSubTab = "calculator";
  let tabCleanup = null;
  let dialogCleanups = [];

  const dialogHost = createEl("div");
  globalThis.document.body.append(dialogHost);

  function clearDialogs() {
    for (const fn of dialogCleanups) {
      fn();
    }
    dialogCleanups = [];
  }

  function clearTab() {
    if (typeof tabCleanup === "function") {
      tabCleanup();
      tabCleanup = null;
    }
  }

  function renderEmptyState(detail) {
    const joinButton = buildJoinByCodeButton(dialogHost, detail.organization_uuid);
    if (!detail.can_create_building) {
      setChildren(root, [
        createEl("section", { className: "card stack empty-state-card", "data-guide-id": "building-empty" }, [
          createEl("h1", { text: t("nav.building") }),
          createEl("p", { className: "text-secondary", text: t("topbar.select_building_hint") }),
          joinButton,
        ]),
      ]);
      return;
    }

    const errorEl = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
    const { gridEl, collectPayload, refreshJurisdictionOnError } = buildBuildingFormFields({ prefix: "first-bld" });
    const submitBtn = createEl("button", {
      type: "submit",
      className: "btn btn-primary",
      text: t("building.create_first_cta"),
    });

    const formEl = createEl("form", { className: "stack", novalidate: true }, [
      errorEl,
      gridEl,
      createEl("div", { className: "cluster", style: { justifyContent: "flex-end" } }, [submitBtn]),
    ]);

    formEl.addEventListener("submit", async (event) => {
      event.preventDefault();
      errorEl.hidden = true;
      await withButtonLock(submitBtn, async () => {
        const { error, payload } = await collectPayload();
        if (error) {
          errorEl.textContent = error;
          errorEl.hidden = false;
          return;
        }
        try {
          const { created } = await createBuildingWithDiscovery(payload, dialogHost, submitBtn);
          if (!created) return;
          showToast(t("building.created_toast"), { variant: "success" });
          dispatchBuildingContextRefresh(created.public_uuid);
        } catch (err) {
          refreshJurisdictionOnError(err);
          errorEl.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
          errorEl.hidden = false;
        }
      });
    });

    setChildren(root, [
      createEl("div", { className: "stack" }, [
        createEl("section", { className: "view-toolbar", "data-guide-id": "building-header" }, [
          createEl("div", {}, [
            createEl("h1", { text: t("building.create_first_title") }),
            createEl("p", { className: "text-sm text-secondary", text: t("building.create_first_subtitle") }),
          ]),
        ]),
        createEl("section", { className: "card stack", "data-guide-id": "building-create-first" }, [joinButton, formEl]),
      ]),
    ]);
  }

  function renderActiveBuilding(detail, state) {
    clearDialogs();
    clearTab();

    if (activeTab === "oil" && !detail.has_oil_tank) {
      activeTab = "info";
    }

    const newBuildingModal = detail.can_create_building ? createNewBuildingDialog({ dialogHost }) : null;
    const ibanModal = detail.can_edit_building
      ? createIbanStepUpDialog({ dialogHost, detail, onSaved: loadAndRender })
      : null;
    if (newBuildingModal) {
      dialogCleanups.push(() => newBuildingModal.destroy());
    }
    if (ibanModal) {
      dialogCleanups.push(() => ibanModal.destroy());
    }
    const paymentProfiles = detail.can_edit_building && detail.has_iban
      ? createPaymentProfilesDialog({ hostContainer: dialogHost })
      : null;
    if (paymentProfiles) dialogCleanups.push(() => paymentProfiles.destroy());

    const tabs = [
      { id: "info", label: t("building.tab_info"), guideId: "building-tab-info" },
      { id: "profiles", label: t("building.tab_profiles"), guideId: "building-tab-profiles" },
      { id: "reserve", label: t("building.tab_reserve"), guideId: "building-tab-reserve" },
      ...(detail.has_oil_tank
        ? [{ id: "oil", label: t("building.tab_oil"), guideId: "building-tab-oil" }]
        : []),
    ];

    const tabHost = createEl("div", { className: "stack", role: "tabpanel" });
    const tabButtons = new Map();

    function activateTab(tabId) {
      activeTab = tabId;
      for (const [id, btn] of tabButtons.entries()) {
        const selected = id === tabId;
        btn.setAttribute("aria-selected", String(selected));
        btn.setAttribute("aria-pressed", String(selected));
      }
      clearTab();

      if (tabId === "info") {
        const errorEl = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
        const { gridEl, collectPayload } = buildBuildingFormFields({
          initial: detail,
          readOnly: !detail.can_edit_building,
          prefix: "edit-bld",
        });
        const saveBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("actions.save") });

        const infoForm = createEl("form", { className: "stack", novalidate: true }, [
          errorEl,
          gridEl,
          detail.can_edit_building
            ? createEl("div", { className: "cluster", style: { justifyContent: "flex-end" } }, [saveBtn])
            : null,
        ]);

        infoForm.addEventListener("submit", async (event) => {
          event.preventDefault();
          if (!detail.can_edit_building) {
            return;
          }
          errorEl.hidden = true;
          const { error, payload } = await collectPayload();
          if (error) {
            errorEl.textContent = error;
            errorEl.hidden = false;
            return;
          }
          await withButtonLock(saveBtn, async () => {
            try {
              await updateBuilding(detail.building_uuid, payload);
              showToast(t("building.updated_toast"), { variant: "success" });
              dispatchBuildingContextRefresh(detail.building_uuid);
            } catch (err) {
              errorEl.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
              errorEl.hidden = false;
            }
          });
        });

        const ibanValueEl = createEl("p", {
          className: "text-sm text-secondary num",
          text: detail.has_iban ? (detail.iban_full || detail.iban_masked || "****") : t("building.iban_not_set"),
        });
        const ibanDisplayRow = createEl("div", { className: "cluster" }, [ibanValueEl]);
        if (detail.has_iban && detail.iban_full) {
          const copyIbanBtn = createEl("button", {
            type: "button",
            className: "btn btn-ghost btn-sm",
            text: t("building.iban_copy"),
            onClick: async () => {
              try {
                await globalThis.navigator?.clipboard?.writeText(detail.iban_full);
                showToast(t("building.iban_copied"), { variant: "success" });
              } catch {
                showToast(detail.iban_full, { variant: "info" });
              }
            },
          });
          ibanDisplayRow.append(copyIbanBtn);
        }

        const ibanCard = createEl("section", { className: "card stack", "data-guide-id": "building-iban-card" }, [
          createEl("div", { className: "card-header" }, [
            createEl("div", {}, [
              createEl("h2", { text: t("building.iban_section_title") }),
              ibanDisplayRow,
            ]),
            detail.can_edit_building ? createEl("div", { className: "cluster" }, [
              createEl("button", {
                type: "button", className: "btn btn-secondary", text: t("building.iban_manage_btn"),
                onClick: () => ibanModal?.open(),
              }),
              paymentProfiles ? buildPaymentProfileAction({
                targetUuid: detail.building_uuid,
                onOpen: (targetUuid, trigger) => paymentProfiles.open(targetUuid, trigger, {
                  prefillIban: detail.iban_full,
                }),
              }) : null,
            ]) : null,
          ]),
        ]);

        setChildren(tabHost, [
          createEl("section", { className: "card stack", "data-guide-id": "building-info-card" }, [infoForm]),
          ibanCard,
        ]);
      } else if (tabId === "profiles") {
        tabCleanup = renderProfilesTab({
          host: tabHost,
          detail,
          canEdit: Boolean(detail.can_edit_profiles),
          dialogHost,
          onRefresh: loadAndRender,
        });
      } else if (tabId === "reserve") {
        tabCleanup = renderReserveFundSection({
          host: tabHost,
          detail,
          canEdit: Boolean(detail.can_edit_building),
          dialogHost,
          onRefresh: loadAndRender,
        });
      } else if (tabId === "oil" && detail.has_oil_tank) {
        tabCleanup = renderOilTab({
          host: tabHost,
          detail,
          state,
          canEdit: Boolean(detail.can_edit_oil),
          dialogHost,
          activeSubTab: activeOilSubTab,
          onSubTabChange: (nextSubTab) => {
            activeOilSubTab = nextSubTab;
          },
          onRefresh: loadAndRender,
        });
      }
    }

    const tabListEl = createEl(
      "div",
      { className: "page-tabs", role: "tablist", "data-guide-id": "building-tabs" },
      tabs.map((tab) => {
        const btn = createEl("button", {
          type: "button",
          role: "tab",
          className: "page-tab",
          "aria-selected": "false",
          "data-guide-id": tab.guideId,
          text: tab.label,
          onClick: () => activateTab(tab.id),
        });
        tabButtons.set(tab.id, btn);
        return btn;
      }),
    );

    const toolbarEl = createEl("section", { className: "page-header", "data-guide-id": "building-header" }, [
      createEl("div", { className: "page-header-main" }, [
        createEl("h1", { text: detail.name || t("nav.building") }),
        createEl("div", { className: "cluster" }, [
          createEl("span", { className: "badge badge-neutral", text: detail.country_code }),
          createEl("span", { className: "badge badge-neutral", text: detail.base_currency }),
          detail.has_oil_tank
            ? createEl("span", { className: "badge badge-info", text: t("building.oil_enabled_badge") })
            : null,
        ]),
      ]),
      createEl("div", { className: "page-header-actions" }, [
          buildJoinByCodeButton(dialogHost, detail.organization_uuid),
          newBuildingModal && createEl("button", {
            type: "button",
            className: "btn btn-primary",
            "data-guide-id": "building-add-new",
            text: t("building.create_new_btn"),
            onClick: () => newBuildingModal?.open(),
          }),
      ]),
    ]);

    setChildren(root, [createEl("div", { className: "stack" }, [toolbarEl, tabListEl, tabHost])]);
    activateTab(activeTab);
  }

  async function loadAndRender() {
    if (destroyed) {
      return;
    }
    const state = store.getState();
    activeController?.abort();
    activeController = new AbortController();
    renderSkeleton(root, 3, "card");
    try {
      const detail = await fetchBuildingDetail(state.buildingUuid, { signal: activeController.signal });
      if (destroyed) {
        return;
      }
      if (detail.is_empty || !detail.building_uuid) {
        renderEmptyState(detail);
      } else {
        renderActiveBuilding(detail, state);
      }
    } catch (err) {
      if (destroyed || (err instanceof ApiError && err.isAborted)) {
        return;
      }
      setChildren(root, [
        createEl("section", { className: "card stack" }, [
          createEl("div", {
            className: "alert alert-danger",
            text: err instanceof ApiError ? err.userMessage : t("errors.unknown_error"),
          }),
          createEl("div", { className: "cluster" }, [
            createEl("button", {
              type: "button",
              className: "btn btn-secondary",
              text: t("actions.retry"),
              onClick: loadAndRender,
            }),
          ]),
        ]),
      ]);
    }
  }
  const unsubPeriod = store.on("periodChanged", () => {
    if (activeTab === "oil") {
      loadAndRender();
    }
  });
  const unsubLang = onLanguageChange(() => loadAndRender());
  await loadAndRender();
  return () => {
    destroyed = true;
    activeController?.abort();
    unsubPeriod?.();
    unsubLang?.();
    clearTab();
    clearDialogs();
    for (const dialog of dialogHost.querySelectorAll("dialog[open]")) closeDialog(dialog, "unmount");
    dialogHost.remove();
  };
}
