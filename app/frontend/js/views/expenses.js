/**
 * Koinohrista v2 — Expenses, Provider Payments & Earmarked Advances View (Vanilla ES6+).
 * Responds to `periodChanged` & `buildingChanged`, supports Silo-scoped filters,
 * Table-to-Card (<768px), OCR queue CTA (#ingestion), receipt upload/download,
 * 1-to-N Split, Provider Payments, Earmarked Advances, and stable `data-guide-id` hooks outside `<dialog>`.
 */

import {
  ApiError,
  deleteExpense,
  fetchAdvanceRequests,
  fetchExpenses,
  issueExpense,
  uploadExpenseReceipt,
} from "../core/api.js";
import { getLanguage, onLanguageChange, t } from "../core/i18n.js";
import { createEl, renderSkeleton, setChildren, showToast } from "../core/ui_primitives.js";
import { createTableWithViewToggle } from "../core/view_mode_toggle.js";
import { openExpenseFormDialog, openExpenseSplitDialog } from "./_expenses_modals.js";
import { createOilSettlementDialog } from "./_oil_settlement_dialog.js";
import { openAdvanceDraftDialog, renderAdvancesSection } from "./_expenses_advances.js";
import { openProviderPaymentsDialog } from "./_expenses_provider_dialog.js";
import { FILTER_KEYS, buildExpensesTable, buildFilterCountLabel, filterItems } from "./_expenses_renderers.js";
import { PENDING_EXPENSE_CREATE_KEY } from "../_shell_controls.js";

/**
 * Mount the Expenses & Advances view inside `root`.
 *
 * @param {{ root: HTMLElement, store: any }} ctx
 * @returns {Promise<() => void>}
 */
export async function mount({ root, store }) {
  const mainArea = createEl("div", { className: "stack" });
  const dialogHost = createEl("div", {});
  const receiptInput = createEl("input", {
    type: "file",
    accept: "application/pdf,image/jpeg,image/png,image/webp",
    hidden: true,
  });
  setChildren(root, [mainArea, dialogHost, receiptInput]);

  let unmounted = false;
  let activeTab = "expenses";
  let activeFilter = "all";
  let activeCollectionMode = "";
  let activeStatus = "";
  let advanceStatusFilter = "";
  let activeScope = "period";
  let dateFrom = "";
  let dateTo = "";
  let lastVm = null;
  let lastAdvances = [];
  let pendingUploadUuid = null;
  const oilSettlementDialog = createOilSettlementDialog({
    dialogHost,
    onSaved: () => loadAndRender(),
  });

  receiptInput.addEventListener("change", async () => {
    const file = receiptInput.files?.[0];
    const targetUuid = pendingUploadUuid;
    receiptInput.value = "";
    pendingUploadUuid = null;
    if (!file || !targetUuid) return;
    const formData = new FormData();
    formData.append("file", file);
    try {
      await uploadExpenseReceipt(targetUuid, formData);
      showToast(t("expenses.receipt_uploaded_toast"), { variant: "success" });
      await loadAndRender();
    } catch (err) {
      showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), { variant: "danger" });
    }
  });

  function renderExpensesBody(vm, lang) {
    const filterBtns = FILTER_KEYS.map((key) =>
      createEl("button", {
        type: "button",
        className: "filter-pill",
        "aria-pressed": String(activeFilter === key),
        text: buildFilterCountLabel(vm, key),
        onClick: () => { activeFilter = key; renderView(); },
      }),
    );
    const scopeBtns = ["period", "range", "all"].map((sc) =>
      createEl("button", {
        type: "button",
        className: "scope-pill",
        "aria-pressed": String(activeScope === sc),
        text: t(`period_filter.${sc}`),
        onClick: () => { if (activeScope !== sc) { activeScope = sc; loadAndRender(); } },
      }),
    );
    const scopeControls = [createEl("div", { className: "scope-segmented" }, scopeBtns)];
    if (activeScope === "range") {
      scopeControls.push(
        createEl("input", {
          type: "date", className: "input-sm", "aria-label": t("period_filter.from"),
          title: t("period_filter.from"), value: dateFrom,
          onChange: (ev) => { dateFrom = ev.target.value || ""; loadAndRender(); },
        }),
        createEl("input", {
          type: "date", className: "input-sm", "aria-label": t("period_filter.to"),
          title: t("period_filter.to"), value: dateTo,
          onChange: (ev) => { dateTo = ev.target.value || ""; loadAndRender(); },
        }),
      );
    }

    const modeSelect = createEl("select", {
      className: "input-sm",
      "aria-label": t("finance_v2.collection_mode_label"),
      "data-filter": "collection_mode",
      onChange: (ev) => { activeCollectionMode = ev.target.value || ""; loadAndRender(); },
    }, [
      createEl("option", { value: "", selected: activeCollectionMode === "", text: t("finance_v2.filter_all") }),
      createEl("option", { value: "common_charges", selected: activeCollectionMode === "common_charges", text: t("finance_v2.filter_common_charges") }),
      createEl("option", { value: "standalone", selected: activeCollectionMode === "standalone", text: t("finance_v2.filter_standalone") }),
    ]);

    const statusSelect = createEl("select", {
      className: "input-sm",
      "aria-label": t("expenses.col_status"),
      "data-filter": "status",
      onChange: (ev) => { activeStatus = ev.target.value || ""; loadAndRender(); },
    }, [
      createEl("option", { value: "", selected: activeStatus === "", text: t("finance_v2.filter_all") }),
      createEl("option", { value: "draft", selected: activeStatus === "draft", text: t("finance_v2.advance_status_draft") }),
      createEl("option", { value: "issued", selected: activeStatus === "issued", text: t("finance_v2.advance_status_issued") }),
    ]);

    const toolbar = createEl("section", { className: "card filter-toolbar", "data-guide-id": "expenses-filters" }, [
      createEl("div", { className: "filter-pills" }, [...filterBtns, modeSelect, statusSelect]),
      createEl("div", { className: "cluster" }, scopeControls),
    ]);

    const filtered = filterItems(vm.items, activeFilter);
    const content = filtered.length > 0
      ? buildExpensesTable(filtered, lang, {
          onEdit: (item) =>
            openExpenseFormDialog({
              dialogHost, buildingUuid: vm.building_uuid, year: item.billing_year, month: item.billing_month,
              item, allocationProfiles: vm.allocation_profiles || [], apartments: vm.apartments || [],
              canWriteBuilding: vm.can_write_building, canWriteOwnership: vm.can_write_ownership,
              onSaved: () => loadAndRender(),
            }),
          onSplit: (item) =>
            openExpenseSplitDialog({
              dialogHost, item, allocationProfiles: vm.allocation_profiles || [],
              apartments: vm.apartments || [], onSaved: () => loadAndRender(),
            }),
          onEditOil: (item) => oilSettlementDialog.open({
            buildingUuid: vm.building_uuid, leaseUuid: item.lease_uuid || null,
            expenseBillUuid: item.public_uuid, originType: item.origin_type,
            currency: item.base_currency || vm.base_currency,
          }),
          onUploadReceipt: (item) => {
            pendingUploadUuid = item.public_uuid;
            receiptInput.click();
          },
          onDelete: async (item) => {
            try {
              await deleteExpense(item.public_uuid);
              showToast(t("expenses.deleted_toast"), { variant: "success" });
              await loadAndRender();
            } catch (err) {
              showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), { variant: "danger" });
            }
          },
        })
      : createEl("div", { className: "card empty-state" }, [
          createEl("p", { className: "text-muted", text: t("expenses.empty_state") }),
        ]);

    if (filtered.length > 0) {
      for (const item of filtered) {
        const actionsWrap = content.querySelector(`tr[data-expense-uuid="${item.public_uuid}"] td[data-label="${t("expenses.col_actions")}"] .cluster`);
        if (!actionsWrap) continue;
        if (item.can_write && item.status === "draft") {
          actionsWrap.prepend(createEl("button", {
            type: "button", className: "btn btn-primary btn-sm", "data-action": "issue-expense",
            text: t("finance_v2.advance_status_issued"),
            onClick: async () => {
              try {
                await issueExpense(item.public_uuid);
                showToast(t("expenses.saved_toast"), { variant: "success" });
                await loadAndRender();
              } catch (err) {
                showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), { variant: "danger" });
              }
            },
          }));
        }
        if (item.status !== "void") {
          actionsWrap.append(createEl("button", {
            type: "button", className: "btn btn-secondary btn-sm", "data-action": "provider-payment",
            text: t("finance_v2.record_provider_payment"),
            onClick: () => openProviderPaymentsDialog({ dialogHost, item, onSaved: () => loadAndRender() }),
          }));
        }
      }
    }

    return createEl("div", { className: "stack" }, [
      toolbar,
      filtered.length > 0
        ? createTableWithViewToggle({
          tableKey: "expenses_list",
          tableEl: content,
          guideId: "expenses-list-density-toggle",
        })
        : content,
    ]);
  }

  function renderView() {
    if (unmounted || !lastVm) return;
    const vm = lastVm;
    const lang = getLanguage();
    const state = store.getState();

    const headerActions = [
      createEl("button", {
        type: "button",
        className: Number(vm.pending_ocr_jobs_count) > 0 ? "btn btn-warning" : "btn btn-secondary",
        "data-guide-id": "expenses-ocr-cta",
        text: t("expenses.ocr_queue_cta", { count: vm.pending_ocr_jobs_count || 0 }),
        onClick: () => { globalThis.window.location.hash = "#ingestion"; },
      }),
    ];
    if (vm.can_write_building) {
      headerActions.push(createEl("button", {
        type: "button", className: "btn btn-secondary", "data-action": "header-add-advance",
        text: t("finance_v2.advance_add_btn"),
        onClick: () => openAdvanceDraftDialog({
          dialogHost, buildingUuid: vm.building_uuid,
          allocationProfiles: vm.allocation_profiles || [],
          onSaved: () => { activeTab = "advances"; return loadAndRender(); },
        }),
      }));
    }
    if (vm.can_write) {
      headerActions.push(createEl("button", {
        type: "button", className: "btn btn-primary", "data-guide-id": "expenses-add-btn",
        text: t("expenses.add_btn"),
        onClick: () => openExpenseFormDialog({
          dialogHost, buildingUuid: vm.building_uuid, year: state.year, month: state.month,
          allocationProfiles: vm.allocation_profiles || [], apartments: vm.apartments || [],
          canWriteBuilding: vm.can_write_building, canWriteOwnership: vm.can_write_ownership,
          onSaved: () => loadAndRender(),
        }),
      }));
    }

    const header = createEl("section", { className: "page-header" }, [
      createEl("div", { className: "page-header-main" }, [
        createEl("h1", { className: "section-title", text: t("expenses.title") }),
        createEl("p", { className: "section-subtitle", text: t("expenses.subtitle") }),
      ]),
      createEl("div", { className: "page-header-actions" }, headerActions),
    ]);

    const tabBar = createEl("div", { className: "page-tabs", role: "tablist" }, [
      createEl("button", {
        type: "button", role: "tab", "aria-selected": String(activeTab === "expenses"),
        "data-tab": "expenses",
        className: "page-tab",
        text: `${t("finance_v2.tab_expenses_list")} (${vm.items?.length || 0})`,
        onClick: () => { activeTab = "expenses"; renderView(); },
      }),
      createEl("button", {
        type: "button", role: "tab", "aria-selected": String(activeTab === "advances"),
        "data-tab": "advances",
        className: "page-tab",
        text: `${t("finance_v2.tab_advances_list")} (${lastAdvances.length})`,
        onClick: () => { activeTab = "advances"; renderView(); },
      }),
    ]);

    const body = activeTab === "advances"
      ? renderAdvancesSection({
          advances: advanceStatusFilter ? lastAdvances.filter((a) => a.status === advanceStatusFilter) : lastAdvances,
          statusFilter: advanceStatusFilter,
          onStatusFilter: (st) => { advanceStatusFilter = st; renderView(); },
          canWriteBuilding: Boolean(vm.can_write_building),
          buildingUuid: vm.building_uuid,
          allocationProfiles: vm.allocation_profiles || [],
          dialogHost,
          onSaved: () => loadAndRender(),
        })
      : renderExpensesBody(vm, lang);

    setChildren(mainArea, [header, tabBar, body]);
  }

  async function loadAndRender() {
    if (unmounted) return;
    const state = store.getState();
    if (!state.buildingUuid) return;
    renderSkeleton(mainArea, 4, "card");
    try {
      const [vm, advances] = await Promise.all([
        fetchExpenses({
          buildingUuid: state.buildingUuid,
          year: state.year,
          month: activeScope === "period" ? state.month : null,
          scope: activeScope,
          dateFrom: activeScope === "range" && dateFrom ? dateFrom : null,
          dateTo: activeScope === "range" && dateTo ? dateTo : null,
          collectionMode: activeCollectionMode || null,
          status: activeStatus || null,
        }),
        fetchAdvanceRequests({ buildingUuid: state.buildingUuid }).catch(() => []),
      ]);
      if (unmounted) return;
      lastVm = vm;
      lastAdvances = Array.isArray(advances) ? advances : [];
      renderView();
    } catch (err) {
      if (unmounted) return;
      setChildren(mainArea, [
        createEl("div", { className: "alert alert-danger" }, [
          createEl("span", { text: err instanceof ApiError ? err.userMessage : t("errors.unknown_error") }),
        ]),
      ]);
    }
  }

  const unsubPeriod = store.on("periodChanged", () => loadAndRender());
  const unsubBuilding = store.on("buildingChanged", () => loadAndRender());
  const unsubLang = onLanguageChange(() => renderView());
  await loadAndRender();

  const openCreateFromFab = () => {
    if (unmounted || !lastVm?.can_write) return;
    const state = store.getState();
    openExpenseFormDialog({
      dialogHost, buildingUuid: lastVm.building_uuid, year: state.year, month: state.month,
      allocationProfiles: lastVm.allocation_profiles || [], apartments: lastVm.apartments || [],
      canWriteBuilding: lastVm.can_write_building, canWriteOwnership: lastVm.can_write_ownership,
      onSaved: () => loadAndRender(),
    });
  };
  const onExpenseCreateRequested = () => openCreateFromFab();
  globalThis.window?.addEventListener("expenseCreateRequested", onExpenseCreateRequested);
  try {
    if (globalThis.sessionStorage?.getItem(PENDING_EXPENSE_CREATE_KEY) === "1") {
      globalThis.sessionStorage.removeItem(PENDING_EXPENSE_CREATE_KEY);
      openCreateFromFab();
    }
  } catch {
    // Ignore sessionStorage restrictions.
  }

  return () => {
    unmounted = true;
    unsubPeriod();
    unsubBuilding();
    unsubLang();
    oilSettlementDialog.destroy();
    globalThis.window?.removeEventListener("expenseCreateRequested", onExpenseCreateRequested);
  };
}
